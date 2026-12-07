package vault

import (
	"bytes"
	"compress/gzip"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"time"
)

const gistFilename = "whatsmeow_vault.json"

type GistVault struct {
	Token    string
	GistID   string
	GistDesc string
	DBPath   string
	client   *http.Client
}

type vaultPayload struct {
	Version   int    `json:"version"`
	UpdatedAt string `json:"updated_at"`
	DataB64   string `json:"data_b64"`
}

func NewGistVault(token, gistID, desc, dbPath string) *GistVault {
	if desc == "" {
		desc = "nexus-whatsmeow-session-v1"
	}
	return &GistVault{
		Token:    token,
		GistID:   gistID,
		GistDesc: desc,
		DBPath:   dbPath,
		client:   &http.Client{Timeout: 25 * time.Second},
	}
}

func (v *GistVault) doReq(method, url string, body io.Reader) (*http.Response, error) {
	req, err := http.NewRequest(method, url, body)
	if err != nil {
		return nil, err
	}
	req.Header.Set("Authorization", "Bearer "+v.Token)
	req.Header.Set("Accept", "application/vnd.github+json")
	req.Header.Set("User-Agent", "Nexus-Whatsmeow-Vault")
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	return v.client.Do(req)
}

func (v *GistVault) findGist() error {
	if v.GistID != "" || v.Token == "" {
		return nil
	}
	resp, err := v.doReq("GET", "https://api.github.com/gists?per_page=50", nil)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode != 200 {
		return fmt.Errorf("gist list HTTP %d", resp.StatusCode)
	}
	var gists []struct {
		ID          string                 `json:"id"`
		Description string                 `json:"description"`
		Files       map[string]interface{} `json:"files"`
	}
	if err := json.NewDecoder(resp.Body).Decode(&gists); err != nil {
		return err
	}
	for _, g := range gists {
		if g.Description == v.GistDesc && g.Files[gistFilename] != nil {
			v.GistID = g.ID
			return nil
		}
	}
	return nil
}

func (v *GistVault) Restore() (bool, error) {
	if v.Token == "" {
		return false, nil
	}
	if os.Getenv("RESET_BOT") == "true" {
		fmt.Println("[Vault] RESET_BOT=true -> skipping session restore.")
		return false, nil
	}
	if err := v.findGist(); err != nil {
		return false, err
	}
	if v.GistID == "" {
		return false, nil
	}
	resp, err := v.doReq("GET", "https://api.github.com/gists/"+v.GistID, nil)
	if err != nil {
		return false, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != 200 {
		return false, fmt.Errorf("gist get HTTP %d", resp.StatusCode)
	}
	var g struct {
		Files map[string]struct {
			Content   string `json:"content"`
			RawURL    string `json:"raw_url"`
			Truncated bool   `json:"truncated"`
		} `json:"files"`
	}
	if err := json.NewDecoder(resp.Body).Decode(&g); err != nil {
		return false, err
	}
	f, ok := g.Files[gistFilename]
	if !ok {
		return false, nil
	}
	rawStr := f.Content
	if f.Truncated && f.RawURL != "" {
		r2, err := v.doReq("GET", f.RawURL, nil)
		if err == nil {
			defer r2.Body.Close()
			b, _ := io.ReadAll(r2.Body)
			rawStr = string(b)
		}
	}
	var p vaultPayload
	if err := json.Unmarshal([]byte(rawStr), &p); err != nil || p.DataB64 == "" {
		return false, err
	}
	gzBytes, err := base64.StdEncoding.DecodeString(p.DataB64)
	if err != nil {
		return false, err
	}
	zr, err := gzip.NewReader(bytes.NewReader(gzBytes))
	if err != nil {
		return false, err
	}
	defer zr.Close()
	dbBytes, err := io.ReadAll(zr)
	if err != nil {
		return false, err
	}
	if err := os.MkdirAll(filepath.Dir(v.DBPath), 0755); err != nil {
		return false, err
	}
	if err := os.WriteFile(v.DBPath, dbBytes, 0600); err != nil {
		return false, err
	}
	fmt.Printf("[Vault] Restored whatsmeow session (%d bytes) from Gist %s\n", len(dbBytes), v.GistID)
	return true, nil
}

func (v *GistVault) Sync() error {
	if v.Token == "" {
		return nil
	}
	dbBytes, err := os.ReadFile(v.DBPath)
	if err != nil || len(dbBytes) == 0 {
		return err
	}
	var buf bytes.Buffer
	zw := gzip.NewWriter(&buf)
	if _, err := zw.Write(dbBytes); err != nil {
		return err
	}
	_ = zw.Close()

	payload := vaultPayload{
		Version:   1,
		UpdatedAt: time.Now().UTC().Format(time.RFC3339),
		DataB64:   base64.StdEncoding.EncodeToString(buf.Bytes()),
	}
	contentBytes, _ := json.Marshal(payload)
	bodyMap := map[string]interface{}{
		"description": v.GistDesc,
		"public":      false,
		"files": map[string]interface{}{
			gistFilename: map[string]string{"content": string(contentBytes)},
		},
	}
	reqBytes, _ := json.Marshal(bodyMap)

	_ = v.findGist()
	if v.GistID == "" {
		resp, err := v.doReq("POST", "https://api.github.com/gists", bytes.NewReader(reqBytes))
		if err != nil {
			return err
		}
		defer resp.Body.Close()
		var created struct {
			ID string `json:"id"`
		}
		_ = json.NewDecoder(resp.Body).Decode(&created)
		if created.ID != "" {
			v.GistID = created.ID
			fmt.Printf("[Vault] Created private Gist vault %s\n", v.GistID)
		}
		return nil
	}

	resp, err := v.doReq("PATCH", "https://api.github.com/gists/"+v.GistID, bytes.NewReader(reqBytes))
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode >= 300 {
		return fmt.Errorf("gist patch HTTP %d", resp.StatusCode)
	}
	return nil
}
