// script/sync-newsletter/main_test.go
package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

// ============================================================================
// Mock HTTP Client
// ============================================================================

type mockHTTPClient struct {
	handler func(req *http.Request) (*http.Response, error)
}

func (m *mockHTTPClient) Do(req *http.Request) (*http.Response, error) {
	return m.handler(req)
}

func jsonResponse(status int, body string) *http.Response {
	return &http.Response{
		StatusCode: status,
		Header:     http.Header{"Content-Type": []string{"application/json"}},
		Body:       io.NopCloser(strings.NewReader(body)),
	}
}

// ============================================================================
// Path Parsing & Diffing Tests
// ============================================================================

func TestParseIssuePath(t *testing.T) {
	tests := []struct {
		path   string
		want   Issue
		wantOK bool
	}{
		{"2026/graph0526.pdf", Issue{2026, 5}, true},
		{"1971/graph0471.pdf", Issue{1971, 4}, true},
		{"2000/graph0100.pdf", Issue{2000, 1}, true},
		{"2009/graph1209.pdf", Issue{2009, 12}, true},
		// Invalid or ignored paths
		{"README.md", Issue{}, false},
		{"2010/November Raffle.pdf", Issue{}, false},
		{"2025/graph0124.pdf", Issue{}, false},     // mismatched YY suffix
		{"2026/graph0525.pdf", Issue{}, false},     // mismatched YY suffix
		{"2026/graph0026.pdf", Issue{}, false},     // month 00
		{"2026/graph1326.pdf", Issue{}, false},     // month 13
		{"2026/graph0526.PDF", Issue{}, false},     // wrong extension case
		{"sub/2026/graph0526.pdf", Issue{}, false}, // nested directory
		{"2026/graph526.pdf", Issue{}, false},      // 1-digit month
		{"2026/graph0526.pdf.bak", Issue{}, false}, // extra suffix
		{"26/graph0526.pdf", Issue{}, false},       // 2-digit year dir
		{"2026", Issue{}, false},                   // directory entry
	}

	for _, tt := range tests {
		t.Run(tt.path, func(t *testing.T) {
			got, ok := parseIssuePath(tt.path)
			if ok != tt.wantOK || got != tt.want {
				t.Errorf("parseIssuePath(%q) = (%+v, %v); want (%+v, %v)", tt.path, got, ok, tt.want, tt.wantOK)
			}
		})
	}
}

func TestDiffIssues(t *testing.T) {
	existing := map[Issue]bool{
		{2025, 12}: true,
		{2026, 1}:  true,
		{2026, 2}:  true,
	}
	fetched := map[Issue]bool{
		{2025, 12}: true,
		{2026, 1}:  true,
		{2026, 6}:  true,
		{2026, 5}:  true,
		{2025, 11}: true,
	}

	added, removed := diffIssues(existing, fetched)
	wantAdded := []string{"November 2025", "May 2026", "June 2026"}
	wantRemoved := []string{"February 2026"}

	if !reflect.DeepEqual(added, wantAdded) {
		t.Errorf("added = %v; want %v", added, wantAdded)
	}
	if !reflect.DeepEqual(removed, wantRemoved) {
		t.Errorf("removed = %v; want %v", removed, wantRemoved)
	}

	// Identical sets must yield empty non-nil slices so JSON encodes [].
	addedEmpty, removedEmpty := diffIssues(existing, existing)
	if addedEmpty == nil || len(addedEmpty) != 0 {
		t.Errorf("expected non-nil empty added slice, got %#v", addedEmpty)
	}
	if removedEmpty == nil || len(removedEmpty) != 0 {
		t.Errorf("expected non-nil empty removed slice, got %#v", removedEmpty)
	}
}

// ============================================================================
// GitHub API Fetching Tests
// ============================================================================

func TestFetchIssuesGitTree(t *testing.T) {
	t.Run("parses valid blobs, ignores noise, sends auth header", func(t *testing.T) {
		var gotAuth, gotAccept, gotUA, gotURL string
		client := &mockHTTPClient{
			handler: func(req *http.Request) (*http.Response, error) {
				gotURL = req.URL.String()
				gotAuth = req.Header.Get("Authorization")
				gotAccept = req.Header.Get("Accept")
				gotUA = req.Header.Get("User-Agent")
				return jsonResponse(http.StatusOK, `{
					"truncated": false,
					"tree": [
						{"path": "README.md", "type": "blob"},
						{"path": "2010", "type": "tree"},
						{"path": "2010/November Raffle.pdf", "type": "blob"},
						{"path": "2025/graph0124.pdf", "type": "blob"},
						{"path": "2025/graph1225.pdf", "type": "tree"},
						{"path": "2025/graph1225.pdf", "type": "blob"},
						{"path": "2026/graph0526.pdf", "type": "blob"},
						{"path": "2026/graph0626.pdf", "type": "blob"}
					]
				}`), nil
			},
		}

		opts := SyncOptions{
			Repo:    "PAARA-org/PAARAgraphs",
			Branch:  "main",
			Token:   "secret-tok",
			APIBase: "https://api.example.test/",
		}
		issues, err := fetchIssues(client, opts, io.Discard)
		if err != nil {
			t.Fatalf("fetchIssues failed: %v", err)
		}

		wantURL := "https://api.example.test/repos/PAARA-org/PAARAgraphs/git/trees/main?recursive=1"
		if gotURL != wantURL {
			t.Errorf("request URL = %q; want %q", gotURL, wantURL)
		}
		if gotAuth != "Bearer secret-tok" {
			t.Errorf("Authorization = %q; want %q", gotAuth, "Bearer secret-tok")
		}
		if gotAccept != "application/vnd.github+json" {
			t.Errorf("Accept = %q; want %q", gotAccept, "application/vnd.github+json")
		}
		if gotUA != userAgent {
			t.Errorf("User-Agent = %q; want %q", gotUA, userAgent)
		}

		want := map[Issue]bool{
			{2025, 12}: true,
			{2026, 5}:  true,
			{2026, 6}:  true,
		}
		if !reflect.DeepEqual(issues, want) {
			t.Errorf("issues = %v; want %v", issues, want)
		}
	})

	t.Run("omits Authorization header when token is empty", func(t *testing.T) {
		var gotAuth string
		client := &mockHTTPClient{
			handler: func(req *http.Request) (*http.Response, error) {
				gotAuth = req.Header.Get("Authorization")
				return jsonResponse(http.StatusOK, `{
					"truncated": false,
					"tree": [{"path": "2026/graph0126.pdf", "type": "blob"}]
				}`), nil
			},
		}
		opts := SyncOptions{Repo: defaultRepo, Branch: defaultBranch, APIBase: defaultAPIBase}
		if _, err := fetchIssues(client, opts, io.Discard); err != nil {
			t.Fatalf("fetchIssues failed: %v", err)
		}
		if gotAuth != "" {
			t.Errorf("expected empty Authorization header, got %q", gotAuth)
		}
	})

	t.Run("empty or invalid-only tree returns error", func(t *testing.T) {
		client := &mockHTTPClient{
			handler: func(req *http.Request) (*http.Response, error) {
				return jsonResponse(http.StatusOK, `{
					"truncated": false,
					"tree": [
						{"path": "README.md", "type": "blob"},
						{"path": "2026/graph0125.pdf", "type": "blob"}
					]
				}`), nil
			},
		}
		opts := SyncOptions{Repo: defaultRepo, Branch: defaultBranch, APIBase: defaultAPIBase}
		_, err := fetchIssues(client, opts, io.Discard)
		if err == nil || !strings.Contains(err.Error(), "no valid newsletter PDFs") {
			t.Fatalf("expected zero-issues error, got %v", err)
		}
	})

	t.Run("HTTP error returns error", func(t *testing.T) {
		client := &mockHTTPClient{
			handler: func(req *http.Request) (*http.Response, error) {
				return jsonResponse(http.StatusForbidden, `{"message":"API rate limit exceeded"}`), nil
			},
		}
		opts := SyncOptions{Repo: defaultRepo, Branch: defaultBranch, APIBase: defaultAPIBase}
		_, err := fetchIssues(client, opts, io.Discard)
		if err == nil || !strings.Contains(err.Error(), "HTTP 403") {
			t.Fatalf("expected HTTP 403 error, got %v", err)
		}
	})

	t.Run("network error returns error", func(t *testing.T) {
		client := &mockHTTPClient{
			handler: func(req *http.Request) (*http.Response, error) {
				return nil, errors.New("dial tcp: timeout")
			},
		}
		opts := SyncOptions{Repo: defaultRepo, Branch: defaultBranch, APIBase: defaultAPIBase}
		_, err := fetchIssues(client, opts, io.Discard)
		if err == nil || !strings.Contains(err.Error(), "dial tcp: timeout") {
			t.Fatalf("expected network error, got %v", err)
		}
	})

	t.Run("invalid JSON returns error", func(t *testing.T) {
		client := &mockHTTPClient{
			handler: func(req *http.Request) (*http.Response, error) {
				return jsonResponse(http.StatusOK, `{not-json`), nil
			},
		}
		opts := SyncOptions{Repo: defaultRepo, Branch: defaultBranch, APIBase: defaultAPIBase}
		if _, err := fetchIssues(client, opts, io.Discard); err == nil {
			t.Fatal("expected JSON decode error, got nil")
		}
	})

	t.Run("invalid repo or branch returns error", func(t *testing.T) {
		client := &mockHTTPClient{
			handler: func(req *http.Request) (*http.Response, error) {
				t.Fatal("HTTP client should not be called on invalid options")
				return nil, nil
			},
		}
		if _, err := fetchIssues(client, SyncOptions{Repo: "badrepo", Branch: "main"}, io.Discard); err == nil {
			t.Error("expected error for invalid repo")
		}
		if _, err := fetchIssues(client, SyncOptions{Repo: "PAARA-org/PAARAgraphs", Branch: ""}, io.Discard); err == nil {
			t.Error("expected error for empty branch")
		}
	})
}

func TestFetchIssuesTruncatedFallbackToContentsAPI(t *testing.T) {
	var requestedURLs []string
	client := &mockHTTPClient{
		handler: func(req *http.Request) (*http.Response, error) {
			u := req.URL.String()
			requestedURLs = append(requestedURLs, u)
			switch u {
			case "https://api.test/repos/PAARA-org/PAARAgraphs/git/trees/main?recursive=1":
				return jsonResponse(http.StatusOK, `{"truncated": true, "tree": []}`), nil
			case "https://api.test/repos/PAARA-org/PAARAgraphs/contents?ref=main":
				return jsonResponse(http.StatusOK, `[
					{"name": "README.md", "path": "README.md", "type": "file"},
					{"name": ".github", "path": ".github", "type": "dir"},
					{"name": "2026", "path": "2026", "type": "dir"},
					{"name": "2025", "path": "2025", "type": "dir"},
					{"name": "notes", "path": "notes", "type": "dir"}
				]`), nil
			case "https://api.test/repos/PAARA-org/PAARAgraphs/contents/2025?ref=main":
				return jsonResponse(http.StatusOK, `[
					{"name": "graph1225.pdf", "path": "2025/graph1225.pdf", "type": "file"},
					{"name": "graph1124.pdf", "path": "2025/graph1124.pdf", "type": "file"},
					{"name": "sub", "path": "2025/sub", "type": "dir"}
				]`), nil
			case "https://api.test/repos/PAARA-org/PAARAgraphs/contents/2026?ref=main":
				return jsonResponse(http.StatusOK, `[
					{"name": "graph0126.pdf", "path": "", "type": "file"},
					{"name": "November Raffle.pdf", "path": "2026/November Raffle.pdf", "type": "file"}
				]`), nil
			default:
				return jsonResponse(http.StatusNotFound, `{"message":"not found"}`), nil
			}
		},
	}

	var stderr bytes.Buffer
	opts := SyncOptions{
		Repo:    defaultRepo,
		Branch:  defaultBranch,
		APIBase: "https://api.test",
	}
	issues, err := fetchIssues(client, opts, &stderr)
	if err != nil {
		t.Fatalf("fetchIssues fallback failed: %v", err)
	}

	want := map[Issue]bool{
		{2025, 12}: true,
		{2026, 1}:  true,
	}
	if !reflect.DeepEqual(issues, want) {
		t.Errorf("issues = %v; want %v", issues, want)
	}

	if !strings.Contains(stderr.String(), "truncated") {
		t.Errorf("expected truncation notice on stderr, got %q", stderr.String())
	}

	wantOrder := []string{
		"https://api.test/repos/PAARA-org/PAARAgraphs/git/trees/main?recursive=1",
		"https://api.test/repos/PAARA-org/PAARAgraphs/contents?ref=main",
		"https://api.test/repos/PAARA-org/PAARAgraphs/contents/2025?ref=main",
		"https://api.test/repos/PAARA-org/PAARAgraphs/contents/2026?ref=main",
	}
	if !reflect.DeepEqual(requestedURLs, wantOrder) {
		t.Errorf("requests = %v; want %v", requestedURLs, wantOrder)
	}
}

func TestFetchIssuesContentsFallbackError(t *testing.T) {
	client := &mockHTTPClient{
		handler: func(req *http.Request) (*http.Response, error) {
			u := req.URL.String()
			switch u {
			case "https://api.test/repos/PAARA-org/PAARAgraphs/git/trees/main?recursive=1":
				return jsonResponse(http.StatusOK, `{"truncated": true, "tree": []}`), nil
			case "https://api.test/repos/PAARA-org/PAARAgraphs/contents?ref=main":
				return jsonResponse(http.StatusOK, `[{"name": "2026", "path": "2026", "type": "dir"}]`), nil
			default:
				return jsonResponse(http.StatusInternalServerError, `server error`), nil
			}
		},
	}

	opts := SyncOptions{Repo: defaultRepo, Branch: defaultBranch, APIBase: "https://api.test"}
	_, err := fetchIssues(client, opts, io.Discard)
	if err == nil || !strings.Contains(err.Error(), "HTTP 500") {
		t.Fatalf("expected HTTP 500 error from year contents fetch, got %v", err)
	}
}

// ============================================================================
// Table Formatting & Real newsletter.md Byte-for-Byte Tests
// ============================================================================

func TestRenderArchiveTableBlankVsDashRule(t *testing.T) {
	issues := map[Issue]bool{
		{2026, 1}:  true,
		{2026, 4}:  true, // Feb & Mar are before max (2026, 4) -> "-", May..Dec are after -> blank
		{2025, 1}:  true,
		{2025, 12}: true,
	}

	lines, err := renderArchiveTable(issues, "PAARA-org/PAARAgraphs", "main")
	if err != nil {
		t.Fatalf("renderArchiveTable failed: %v", err)
	}
	if len(lines) != 4 {
		t.Fatalf("expected 4 lines (header, sep, 2026, 2025), got %d", len(lines))
	}

	wantHeader := " |      | JAN | FEB | MAR | APR | MAY | JUN | JUL | AUG | SEP | OCT | NOV | DEC |"
	wantSep := " |------|-----|-----|-----|-----|-----|-----|-----|-----|-----|-----|-----|-----|"
	if lines[0] != wantHeader {
		t.Errorf("header = %q; want %q", lines[0], wantHeader)
	}
	if lines[1] != wantSep {
		t.Errorf("sep = %q; want %q", lines[1], wantSep)
	}

	want2026 := ` | 2026 | [<img src="/images/newsletter/jan.png" width="25" height="25" alt="JAN">](https://docs.google.com/viewer?url=https://github.com/PAARA-org/PAARAgraphs/blob/main/2026/graph0126.pdf?raw=true){:target="_blank"} | - | - | [<img src="/images/newsletter/apr.png" width="25" height="25" alt="APR">](https://docs.google.com/viewer?url=https://github.com/PAARA-org/PAARAgraphs/blob/main/2026/graph0426.pdf?raw=true){:target="_blank"} | | | | | | | | |`
	if lines[2] != want2026 {
		t.Errorf("2026 row mismatch:\ngot:  %q\nwant: %q", lines[2], want2026)
	}

	// 2025 has Jan and Dec, with Feb..Nov as " - |".
	if !strings.HasPrefix(lines[3], " | 2025 | [<img src=\"/images/newsletter/jan.png\"") {
		t.Errorf("2025 row start unexpected: %q", lines[3])
	}
	if strings.Count(lines[3], " - |") != 10 {
		t.Errorf("expected 10 missing dash cells in 2025 row, got %d in %q", strings.Count(lines[3], " - |"), lines[3])
	}
	if strings.Contains(lines[3], "| |") {
		t.Errorf("2025 row should not have blank future cells: %q", lines[3])
	}
}

func TestRenderArchiveTableMatchesRealNewsletterMDByteForByte(t *testing.T) {
	realPath := filepath.Join("..", "..", "newsletter.md")
	raw, err := os.ReadFile(realPath)
	if err != nil {
		t.Fatalf("failed to read %s: %v", realPath, err)
	}
	original := string(raw)

	// Extract the current issues from the real newsletter.md archive table.
	lines := strings.Split(strings.TrimSuffix(original, "\n"), "\n")
	existingIssues := parseExistingTableIssues(lines)
	if len(existingIssues) < 600 {
		t.Fatalf("expected >600 historical issues in newsletter.md, parsed %d", len(existingIssues))
	}

	// Re-rendering with the exact same set of issues must reproduce newsletter.md byte-for-byte
	// (covering all historical rows 1971-2025 plus 2026, intro, and Staff section).
	updated, parsedFromSection, err := updateNewsletterContent(original, existingIssues, defaultRepo, defaultBranch)
	if err != nil {
		t.Fatalf("updateNewsletterContent failed: %v", err)
	}
	if !reflect.DeepEqual(parsedFromSection, existingIssues) {
		t.Errorf("section issue parse mismatch: got %d issues, want %d", len(parsedFromSection), len(existingIssues))
	}
	if updated != original {
		origLines := strings.Split(original, "\n")
		updLines := strings.Split(updated, "\n")
		for i := 0; i < len(origLines) && i < len(updLines); i++ {
			if origLines[i] != updLines[i] {
				t.Fatalf("first diff at line %d:\ngot:  %q\nwant: %q", i+1, updLines[i], origLines[i])
			}
		}
		t.Fatalf("length mismatch: got %d lines, want %d lines", len(updLines), len(origLines))
	}
}

// ============================================================================
// In-Place Update, Dry-Run, Idempotency & JSON Output Tests
// ============================================================================

const sampleNewsletterMD = `# PAARAgraphs Newsletter

Custom intro paragraph that must stay untouched.

## Archive

 |      | JAN | FEB | MAR | APR | MAY | JUN | JUL | AUG | SEP | OCT | NOV | DEC |
 |------|-----|-----|-----|-----|-----|-----|-----|-----|-----|-----|-----|-----|
 | 2026 | [<img src="/images/newsletter/jan.png" width="25" height="25" alt="JAN">](https://docs.google.com/viewer?url=https://github.com/PAARA-org/PAARAgraphs/blob/main/2026/graph0126.pdf?raw=true){:target="_blank"} | [<img src="/images/newsletter/feb.png" width="25" height="25" alt="FEB">](https://docs.google.com/viewer?url=https://github.com/PAARA-org/PAARAgraphs/blob/main/2026/graph0226.pdf?raw=true){:target="_blank"} | | | | | | | | | | |

## Staff

| Position | Name | Call Sign | Email |
| --- | --- | --- | --- |
| Editor | Custom Edited Staff | W6XYZ | <editor@example.org> |
`

func TestUpdateNewsletterContentErrors(t *testing.T) {
	issues := map[Issue]bool{{2026, 1}: true}

	t.Run("empty file", func(t *testing.T) {
		if _, _, err := updateNewsletterContent("", issues, defaultRepo, defaultBranch); err == nil {
			t.Error("expected error for empty file")
		}
	})

	t.Run("missing Archive heading", func(t *testing.T) {
		if _, _, err := updateNewsletterContent("# Title\n\n## Staff\n", issues, defaultRepo, defaultBranch); err == nil {
			t.Error("expected error when ## Archive is missing")
		}
	})

	t.Run("missing table under Archive", func(t *testing.T) {
		content := "# Title\n\n## Archive\n\nNo table here.\n\n## Staff\n\n| A | B |\n|---|---|\n"
		if _, _, err := updateNewsletterContent(content, issues, defaultRepo, defaultBranch); err == nil {
			t.Error("expected error when no pipe table exists under ## Archive")
		}
	})

	t.Run("zero issues", func(t *testing.T) {
		if _, _, err := updateNewsletterContent(sampleNewsletterMD, map[Issue]bool{}, defaultRepo, defaultBranch); err == nil {
			t.Error("expected error for empty issues map")
		}
	})
}

func TestRunWithClientEndToEnd(t *testing.T) {
	treeJSON := `{
		"truncated": false,
		"tree": [
			{"path": "2026/graph0126.pdf", "type": "blob"},
			{"path": "2026/graph0526.pdf", "type": "blob"},
			{"path": "2026/graph0626.pdf", "type": "blob"}
		]
	}`

	client := &mockHTTPClient{
		handler: func(req *http.Request) (*http.Response, error) {
			return jsonResponse(http.StatusOK, treeJSON), nil
		},
	}

	t.Run("dry-run reports diff in JSON without writing file", func(t *testing.T) {
		tmp := t.TempDir()
		mdPath := filepath.Join(tmp, "newsletter.md")
		if err := os.WriteFile(mdPath, []byte(sampleNewsletterMD), 0644); err != nil {
			t.Fatal(err)
		}

		var out bytes.Buffer
		opts := SyncOptions{
			File:    mdPath,
			Repo:    defaultRepo,
			Branch:  defaultBranch,
			APIBase: "https://api.test",
			DryRun:  true,
			JSON:    true,
		}
		res, err := runWithClient(client, opts, &out, io.Discard)
		if err != nil {
			t.Fatalf("runWithClient dry-run failed: %v", err)
		}
		if !res.Changed {
			t.Error("expected Changed=true")
		}

		// File on disk must be untouched.
		after, err := os.ReadFile(mdPath)
		if err != nil {
			t.Fatal(err)
		}
		if string(after) != sampleNewsletterMD {
			t.Error("dry-run modified the file on disk")
		}

		// Verify exact JSON output.
		var decoded SyncResult
		if err := json.Unmarshal(out.Bytes(), &decoded); err != nil {
			t.Fatalf("invalid JSON output %q: %v", out.String(), err)
		}
		want := SyncResult{
			Changed: true,
			Added:   []string{"May 2026", "June 2026"},
			Removed: []string{"February 2026"},
		}
		if !reflect.DeepEqual(decoded, want) {
			t.Errorf("JSON output = %+v; want %+v", decoded, want)
		}
	})

	t.Run("updates file preserving intro and custom Staff, then idempotent rerun", func(t *testing.T) {
		tmp := t.TempDir()
		mdPath := filepath.Join(tmp, "newsletter.md")
		if err := os.WriteFile(mdPath, []byte(sampleNewsletterMD), 0644); err != nil {
			t.Fatal(err)
		}

		var out1 bytes.Buffer
		opts := SyncOptions{
			File:    mdPath,
			Repo:    defaultRepo,
			Branch:  defaultBranch,
			APIBase: "https://api.test",
			JSON:    false,
		}
		res1, err := runWithClient(client, opts, &out1, io.Discard)
		if err != nil {
			t.Fatalf("first run failed: %v", err)
		}
		if !res1.Changed {
			t.Error("expected Changed=true on first run")
		}
		if !strings.Contains(out1.String(), "Updated") || !strings.Contains(out1.String(), "May 2026, June 2026") {
			t.Errorf("unexpected human summary: %q", out1.String())
		}

		updatedBytes, err := os.ReadFile(mdPath)
		if err != nil {
			t.Fatal(err)
		}
		updated := string(updatedBytes)
		if !strings.Contains(updated, "Custom intro paragraph that must stay untouched.") {
			t.Error("intro text was not preserved")
		}
		if !strings.Contains(updated, "| Editor | Custom Edited Staff | W6XYZ | <editor@example.org> |") {
			t.Error("custom Staff section was not preserved")
		}
		if !strings.Contains(updated, "2026/graph0526.pdf") || !strings.Contains(updated, "2026/graph0626.pdf") {
			t.Error("newly added issues missing from updated table")
		}
		if strings.Contains(updated, "2026/graph0226.pdf") {
			t.Error("removed issue still present in updated table")
		}

		// Second run with JSON output must be idempotent and encode empty arrays as [].
		var out2 bytes.Buffer
		opts.JSON = true
		res2, err := runWithClient(client, opts, &out2, io.Discard)
		if err != nil {
			t.Fatalf("second run failed: %v", err)
		}
		if res2.Changed {
			t.Error("expected Changed=false on idempotent rerun")
		}
		wantJSON := `{"changed":false,"added":[],"removed":[]}`
		if strings.TrimSpace(out2.String()) != wantJSON {
			t.Errorf("idempotent JSON = %q; want %q", strings.TrimSpace(out2.String()), wantJSON)
		}
	})

	t.Run("missing file returns error", func(t *testing.T) {
		opts := SyncOptions{
			File:    filepath.Join(t.TempDir(), "does-not-exist.md"),
			Repo:    defaultRepo,
			Branch:  defaultBranch,
			APIBase: "https://api.test",
		}
		if _, err := runWithClient(client, opts, io.Discard, io.Discard); err == nil {
			t.Fatal("expected error for missing file")
		}
	})
}

func TestParseFlags(t *testing.T) {
	t.Run("defaults and GITHUB_TOKEN env fallback", func(t *testing.T) {
		getenv := func(k string) string {
			if k == "GITHUB_TOKEN" {
				return "env-token-123"
			}
			return ""
		}
		opts, err := parseFlags([]string{}, getenv)
		if err != nil {
			t.Fatalf("parseFlags failed: %v", err)
		}
		if opts.File != defaultFile || opts.Repo != defaultRepo || opts.Branch != defaultBranch || opts.APIBase != defaultAPIBase {
			t.Errorf("unexpected defaults: %+v", opts)
		}
		if opts.Token != "env-token-123" {
			t.Errorf("Token = %q; want env-token-123", opts.Token)
		}
		if opts.DryRun || opts.JSON {
			t.Errorf("expected DryRun=false, JSON=false; got %+v", opts)
		}
	})

	t.Run("explicit flags override env", func(t *testing.T) {
		getenv := func(k string) string { return "env-token-123" }
		opts, err := parseFlags([]string{
			"-file", "custom.md",
			"-repo", "org/archive",
			"-branch", "dev",
			"-token", "cli-token",
			"-api-base", "http://localhost:8080",
			"-dry-run",
			"-json",
		}, getenv)
		if err != nil {
			t.Fatalf("parseFlags failed: %v", err)
		}
		if opts.File != "custom.md" || opts.Repo != "org/archive" || opts.Branch != "dev" ||
			opts.Token != "cli-token" || opts.APIBase != "http://localhost:8080" ||
			!opts.DryRun || !opts.JSON {
			t.Errorf("unexpected parsed flags: %+v", opts)
		}
	})

	t.Run("unknown flag returns error", func(t *testing.T) {
		if _, err := parseFlags([]string{"-unknown-flag"}, nil); err == nil {
			t.Error("expected error for unknown flag")
		}
	})
}
