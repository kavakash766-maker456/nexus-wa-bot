package worker

import (
	"bytes"
	"encoding/json"
	"fmt"
	"net/http"
	"time"
)

type IncomingEvent struct {
	EventType    string   `json:"event_type"` // "message" | "poll_vote"
	MessageID    string   `json:"message_id"`
	ChatJID      string   `json:"chat_jid"`
	SenderJID    string   `json:"sender_jid"`
	SenderName   string   `json:"sender_name"`
	IsGroup      bool     `json:"is_group"`
	FromMe       bool     `json:"from_me"`
	Text         string   `json:"text"`
	MediaType    string   `json:"media_type"` // "", "image", "sticker", "audio", "video", "document"
	MediaPath    string   `json:"media_path"`
	MimeType     string   `json:"mime_type"`
	FileName     string   `json:"file_name"`
	QuotedText   string   `json:"quoted_text"`
	PollMsgID    string   `json:"poll_msg_id"`
	SelectedOpts []string `json:"selected_options"`
	TargetGroups []string `json:"target_groups"`
}

type OutgoingAction struct {
	Type        string   `json:"type"` // "text", "voice", "image", "video", "document", "sticker", "poll"
	TargetJID   string   `json:"target_jid"`
	Text        string   `json:"text"`
	FilePath    string   `json:"file_path"`
	FileName    string   `json:"file_name"`
	MimeType    string   `json:"mime_type"`
	Caption     string   `json:"caption"`
	PollName    string   `json:"poll_name"`
	PollOptions []string `json:"poll_options"`
	QuoteID     string   `json:"quote_id"`
	SessionKey  string   `json:"session_key"`
}

type WorkerResponse struct {
	Actions []OutgoingAction `json:"actions"`
}

type Client struct {
	BaseURL string
	http    *http.Client
}

func NewClient(baseURL string) *Client {
	return &Client{
		BaseURL: baseURL,
		http:    &http.Client{Timeout: 600 * time.Second},
	}
}

func (c *Client) Dispatch(ev IncomingEvent) (*WorkerResponse, error) {
	b, err := json.Marshal(ev)
	if err != nil {
		return nil, err
	}
	resp, err := c.http.Post(c.BaseURL+"/handle", "application/json", bytes.NewReader(b))
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode >= 300 {
		return nil, fmt.Errorf("worker HTTP %d", resp.StatusCode)
	}
	var out WorkerResponse
	if err := json.NewDecoder(resp.Body).Decode(&out); err != nil {
		return nil, err
	}
	return &out, nil
}
