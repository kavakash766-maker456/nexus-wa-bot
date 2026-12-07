package main

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"os"
	"os/signal"
	"path/filepath"
	"strings"
	"sync"
	"syscall"
	"time"

	_ "github.com/mattn/go-sqlite3"
	"github.com/mdp/qrterminal/v3"
	"go.mau.fi/whatsmeow"
	"go.mau.fi/whatsmeow/proto/waE2E"
	"go.mau.fi/whatsmeow/store/sqlstore"
	"go.mau.fi/whatsmeow/types"
	"go.mau.fi/whatsmeow/types/events"
	waLog "go.mau.fi/whatsmeow/util/log"
	"google.golang.org/protobuf/proto"

	"github.com/kavakash766-maker456/nexus-wa-bot/internal/vault"
	"github.com/kavakash766-maker456/nexus-wa-bot/internal/worker"
)

var (
	pollMapMu sync.RWMutex
	// Maps poll message ID -> option SHA256/name list stored by whatsmeow automatically via DecryptPollVote,
	// plus session tracking so we know which inbox user voted.
	activePolls = map[string]string{}
)

func main() {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	dbPath := envOr("WA_DB_PATH", "data/whatsmeow.db")
	_ = os.MkdirAll(filepath.Dir(dbPath), 0755)
	_ = os.MkdirAll("/tmp/wa_media", 0755)

	ghToken := firstNonEmpty(os.Getenv("GH_PAT"), os.Getenv("GITHUB_TOKEN"))
	gistVault := vault.NewGistVault(ghToken, os.Getenv("SESSION_VAULT_ID"), os.Getenv("SESSION_VAULT_DESC"), dbPath)
	if restored, err := gistVault.Restore(); err != nil {
		fmt.Printf("[Vault] Restore note: %v\n", err)
	} else if restored {
		fmt.Println("[Vault] Session restored cleanly.")
	}

	dbLog := waLog.Stdout("Database", "WARN", true)
	container, err := sqlstore.New(ctx, "sqlite3", fmt.Sprintf("file:%s?_foreign_keys=on&_busy_timeout=5000", dbPath), dbLog)
	if err != nil {
		panic(fmt.Errorf("sqlite init: %w", err))
	}

	deviceStore, err := container.GetFirstDevice(ctx)
	if err != nil {
		panic(fmt.Errorf("get device: %w", err))
	}

	clientLog := waLog.Stdout("Client", envOr("LOG_LEVEL", "INFO"), true)
	client := whatsmeow.NewClient(deviceStore, clientLog)

	wClient := worker.NewClient(envOr("WORKER_URL", "http://127.0.0.1:8787"))
	waitForWorker(wClient.BaseURL)

	targetGroups := parseCSV(envOr("TARGET_GROUP_JIDS", os.Getenv("TARGET_GROUP_JID")))
	botPhone := strings.TrimSpace(os.Getenv("BOT_PHONE"))

	client.AddEventHandler(func(evt interface{}) {
		switch v := evt.(type) {
		case *events.Message:
			go handleMessage(ctx, client, wClient, v, targetGroups)
		case *events.Connected:
			fmt.Println("✅ [whatsmeow] Connected to WhatsApp!")
			_ = gistVault.Sync()
		}
	})

	if client.Store.ID == nil {
		qrChan, _ := client.GetQRChannel(ctx)
		if err := client.Connect(); err != nil {
			panic(err)
		}
		if botPhone != "" {
			go func() {
				time.Sleep(3 * time.Second)
				code, err := client.PairPhone(ctx, botPhone, true, whatsmeow.PairClientChrome, "Chrome (Linux)")
				if err != nil {
					fmt.Printf("[PairCode] Error: %v\n", err)
				} else {
					fmt.Printf("\n=========================================\n📱 WHATSAPP PAIR CODE (%s): %s\n=========================================\n\n", botPhone, code)
				}
			}()
		}
		for evt := range qrChan {
			if evt.Event == "code" {
				fmt.Println("\n📲 Scan QR Code below (or use Pair Code above):")
				qrterminal.GenerateHalfBlock(evt.Code, qrterminal.L, os.Stdout)
			} else {
				fmt.Println("[QR Event]", evt.Event)
			}
		}
	} else {
		if err := client.Connect(); err != nil {
			panic(err)
		}
	}

	// Periodic session sync + optional runner lifetime exit
	go func() {
		ticker := time.NewTicker(2 * time.Minute)
		defer ticker.Stop()
		for {
			select {
			case <-ctx.Done():
				return
			case <-ticker.C:
				if err := gistVault.Sync(); err != nil {
					fmt.Printf("[Vault] Sync note: %v\n", err)
				}
			}
		}
	}()

	// Local callback server for async background deliveries (movies, big media)
	go func() {
		mux := http.NewServeMux()
		mux.HandleFunc("/send", func(w http.ResponseWriter, r *http.Request) {
			if r.Method != http.MethodPost {
				http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
				return
			}
			var act worker.OutgoingAction
			if err := json.NewDecoder(r.Body).Decode(&act); err != nil {
				http.Error(w, err.Error(), http.StatusBadRequest)
				return
			}
			if err := executeAction(ctx, client, act); err != nil {
				fmt.Printf("[CallbackSend] Action (%s) error: %v\n", act.Type, err)
				http.Error(w, err.Error(), http.StatusInternalServerError)
				return
			}
			w.WriteHeader(http.StatusOK)
			_, _ = w.Write([]byte("OK"))
		})
		if err := http.ListenAndServe("127.0.0.1:8788", mux); err != nil {
			fmt.Printf("[CallbackServer] Error: %v\n", err)
		}
	}()

	sigCh := make(chan os.Signal, 1)
	signal.Notify(sigCh, os.Interrupt, syscall.SIGTERM)
	<-sigCh
	fmt.Println("🛑 Shutting down & syncing WhatsApp session...")
	_ = gistVault.Sync()
	client.Disconnect()
}

func handleMessage(ctx context.Context, client *whatsmeow.Client, wClient *worker.Client, v *events.Message, targetGroups []string) {
	if v.Info.IsFromMe {
		return
	}
	chatJID := v.Info.Chat.String()
	senderJID := v.Info.Sender.String()
	isGroup := v.Info.IsGroup

	// Handle Poll Votes
	if v.Message.PollUpdateMessage != nil {
		vote, err := client.DecryptPollVote(ctx, v)
		if err != nil {
			fmt.Printf("[Poll] Decrypt error: %v\n", err)
			return
		}
		var selected []string
		for _, opt := range vote.SelectedOptions {
			selected = append(selected, fmt.Sprintf("%x", opt))
		}
		pollID := v.Message.PollUpdateMessage.GetPollCreationMessageKey().GetID()
		ev := worker.IncomingEvent{
			EventType:    "poll_vote",
			MessageID:    v.Info.ID,
			ChatJID:      chatJID,
			SenderJID:    senderJID,
			SenderName:   v.Info.PushName,
			IsGroup:      isGroup,
			PollMsgID:    pollID,
			SelectedOpts: selected,
			TargetGroups: targetGroups,
		}
		dispatchAndSend(ctx, client, wClient, ev)
		return
	}

	text := extractText(v.Message)
	mediaType, mediaPath, mimeType, fileName := downloadIncomingMedia(ctx, client, v)

	if text == "" && mediaType == "" {
		return
	}

	ev := worker.IncomingEvent{
		EventType:    "message",
		MessageID:    v.Info.ID,
		ChatJID:      chatJID,
		SenderJID:    senderJID,
		SenderName:   v.Info.PushName,
		IsGroup:      isGroup,
		Text:         text,
		MediaType:    mediaType,
		MediaPath:    mediaPath,
		MimeType:     mimeType,
		FileName:     fileName,
		TargetGroups: targetGroups,
	}
	dispatchAndSend(ctx, client, wClient, ev)
	if mediaPath != "" {
		_ = os.Remove(mediaPath)
	}
}

func dispatchAndSend(ctx context.Context, client *whatsmeow.Client, wClient *worker.Client, ev worker.IncomingEvent) {
	resp, err := wClient.Dispatch(ev)
	if err != nil {
		fmt.Printf("[Worker] Error: %v\n", err)
		return
	}
	for _, act := range resp.Actions {
		if err := executeAction(ctx, client, act); err != nil {
			fmt.Printf("[Send] Action (%s) error: %v\n", act.Type, err)
		}
	}
}

func executeAction(ctx context.Context, client *whatsmeow.Client, act worker.OutgoingAction) error {
	jid, err := types.ParseJID(act.TargetJID)
	if err != nil {
		return err
	}

	switch act.Type {
	case "text":
		msg := &waE2E.Message{Conversation: proto.String(act.Text)}
		_, err := client.SendMessage(ctx, jid, msg)
		return err

	case "poll":
		msg := client.BuildPollCreation(act.PollName, act.PollOptions, 1)
		resp, err := client.SendMessage(ctx, jid, msg)
		if err == nil {
			pollMapMu.Lock()
			activePolls[resp.ID] = act.SessionKey
			pollMapMu.Unlock()
		}
		return err

	case "voice":
		data, err := os.ReadFile(act.FilePath)
		if err != nil {
			return err
		}
		defer os.Remove(act.FilePath)
		up, err := client.Upload(ctx, data, whatsmeow.MediaAudio)
		if err != nil {
			return err
		}
		msg := &waE2E.Message{
			AudioMessage: &waE2E.AudioMessage{
				URL:           proto.String(up.URL),
				DirectPath:    proto.String(up.DirectPath),
				MediaKey:      up.MediaKey,
				Mimetype:      proto.String("audio/ogg; codecs=opus"),
				FileEncSHA256: up.FileEncSHA256,
				FileSHA256:    up.FileSHA256,
				FileLength:    proto.Uint64(uint64(len(data))),
				PTT:           proto.Bool(true),
			},
		}
		_, err = client.SendMessage(ctx, jid, msg)
		return err

	case "image":
		data, err := os.ReadFile(act.FilePath)
		if err != nil {
			return err
		}
		defer os.Remove(act.FilePath)
		up, err := client.Upload(ctx, data, whatsmeow.MediaImage)
		if err != nil {
			return err
		}
		msg := &waE2E.Message{
			ImageMessage: &waE2E.ImageMessage{
				URL:           proto.String(up.URL),
				DirectPath:    proto.String(up.DirectPath),
				MediaKey:      up.MediaKey,
				Mimetype:      proto.String(orDefault(act.MimeType, "image/jpeg")),
				Caption:       proto.String(act.Caption),
				FileEncSHA256: up.FileEncSHA256,
				FileSHA256:    up.FileSHA256,
				FileLength:    proto.Uint64(uint64(len(data))),
			},
		}
		_, err = client.SendMessage(ctx, jid, msg)
		return err

	case "sticker":
		data, err := os.ReadFile(act.FilePath)
		if err != nil {
			return err
		}
		defer os.Remove(act.FilePath)
		up, err := client.Upload(ctx, data, whatsmeow.MediaImage)
		if err != nil {
			return err
		}
		msg := &waE2E.Message{
			StickerMessage: &waE2E.StickerMessage{
				URL:           proto.String(up.URL),
				DirectPath:    proto.String(up.DirectPath),
				MediaKey:      up.MediaKey,
				Mimetype:      proto.String("image/webp"),
				FileEncSHA256: up.FileEncSHA256,
				FileSHA256:    up.FileSHA256,
				FileLength:    proto.Uint64(uint64(len(data))),
			},
		}
		_, err = client.SendMessage(ctx, jid, msg)
		return err

	case "video":
		data, err := os.ReadFile(act.FilePath)
		if err != nil {
			return err
		}
		defer os.Remove(act.FilePath)
		up, err := client.Upload(ctx, data, whatsmeow.MediaVideo)
		if err != nil {
			return err
		}
		msg := &waE2E.Message{
			VideoMessage: &waE2E.VideoMessage{
				URL:           proto.String(up.URL),
				DirectPath:    proto.String(up.DirectPath),
				MediaKey:      up.MediaKey,
				Mimetype:      proto.String("video/mp4"),
				Caption:       proto.String(act.Caption),
				FileEncSHA256: up.FileEncSHA256,
				FileSHA256:    up.FileSHA256,
				FileLength:    proto.Uint64(uint64(len(data))),
			},
		}
		_, err = client.SendMessage(ctx, jid, msg)
		return err

	case "document":
		data, err := os.ReadFile(act.FilePath)
		if err != nil {
			return err
		}
		defer os.Remove(act.FilePath)
		up, err := client.Upload(ctx, data, whatsmeow.MediaDocument)
		if err != nil {
			return err
		}
		msg := &waE2E.Message{
			DocumentMessage: &waE2E.DocumentMessage{
				URL:           proto.String(up.URL),
				DirectPath:    proto.String(up.DirectPath),
				MediaKey:      up.MediaKey,
				Mimetype:      proto.String(orDefault(act.MimeType, "application/octet-stream")),
				FileName:      proto.String(orDefault(act.FileName, filepath.Base(act.FilePath))),
				Title:         proto.String(orDefault(act.FileName, filepath.Base(act.FilePath))),
				Caption:       proto.String(act.Caption),
				FileEncSHA256: up.FileEncSHA256,
				FileSHA256:    up.FileSHA256,
				FileLength:    proto.Uint64(uint64(len(data))),
			},
		}
		_, err = client.SendMessage(ctx, jid, msg)
		return err
	}
	return nil
}

func extractText(m *waE2E.Message) string {
	if m == nil {
		return ""
	}
	if m.Conversation != nil {
		return *m.Conversation
	}
	if m.ExtendedTextMessage != nil && m.ExtendedTextMessage.Text != nil {
		return *m.ExtendedTextMessage.Text
	}
	if m.ImageMessage != nil && m.ImageMessage.Caption != nil {
		return *m.ImageMessage.Caption
	}
	if m.VideoMessage != nil && m.VideoMessage.Caption != nil {
		return *m.VideoMessage.Caption
	}
	if m.DocumentMessage != nil && m.DocumentMessage.Caption != nil {
		return *m.DocumentMessage.Caption
	}
	return ""
}

func downloadIncomingMedia(ctx context.Context, client *whatsmeow.Client, v *events.Message) (string, string, string, string) {
	m := v.Message
	if m == nil {
		return "", "", "", ""
	}
	var data []byte
	var err error
	var mtype, mime, fname string

	switch {
	case m.ImageMessage != nil:
		mtype, mime, fname = "image", m.ImageMessage.GetMimetype(), v.Info.ID+".jpg"
		data, err = client.Download(ctx, m.ImageMessage)
	case m.StickerMessage != nil:
		mtype, mime, fname = "sticker", "image/webp", v.Info.ID+".webp"
		data, err = client.Download(ctx, m.StickerMessage)
	case m.AudioMessage != nil:
		mtype, mime, fname = "audio", m.AudioMessage.GetMimetype(), v.Info.ID+".ogg"
		data, err = client.Download(ctx, m.AudioMessage)
	case m.VideoMessage != nil:
		mtype, mime, fname = "video", m.VideoMessage.GetMimetype(), v.Info.ID+".mp4"
		data, err = client.Download(ctx, m.VideoMessage)
	case m.DocumentMessage != nil:
		mtype, mime = "document", m.DocumentMessage.GetMimetype()
		fname = orDefault(m.DocumentMessage.GetFileName(), v.Info.ID+".bin")
		data, err = client.Download(ctx, m.DocumentMessage)
	default:
		return "", "", "", ""
	}
	if err != nil || len(data) == 0 {
		return "", "", "", ""
	}
	outPath := filepath.Join("/tmp/wa_media", fmt.Sprintf("%d_%s", time.Now().UnixNano(), filepath.Base(fname)))
	if err := os.WriteFile(outPath, data, 0644); err != nil {
		return "", "", "", ""
	}
	return mtype, outPath, mime, fname
}

func waitForWorker(baseURL string) {
	for i := 0; i < 30; i++ {
		resp, err := http.Get(baseURL + "/health")
		if err == nil {
			_ = resp.Body.Close()
			if resp.StatusCode == 200 {
				return
			}
		}
		time.Sleep(1 * time.Second)
	}
}

func envOr(k, def string) string {
	if v := strings.TrimSpace(os.Getenv(k)); v != "" {
		return v
	}
	return def
}

func firstNonEmpty(vals ...string) string {
	for _, v := range vals {
		if strings.TrimSpace(v) != "" {
			return strings.TrimSpace(v)
		}
	}
	return ""
}

func orDefault(v, d string) string {
	if strings.TrimSpace(v) == "" {
		return d
	}
	return v
}

func parseCSV(s string) []string {
	var out []string
	for _, p := range strings.Split(s, ",") {
		p = strings.TrimSpace(p)
		if p != "" {
			out = append(out, p)
		}
	}
	return out
}
