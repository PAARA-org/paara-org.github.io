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
// Path Parsing, Existing JSON Parsing & Diffing Tests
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

func TestParseExistingJSON(t *testing.T) {
	t.Run("parses valid JSON and deduplicates", func(t *testing.T) {
		raw := []byte(`{
			"repo": "PAARA-org/PAARAgraphs",
			"branch": "main",
			"years": [
				{"year": 2026, "months": [2, 1, 2]},
				{"year": 2025, "months": [12]}
			]
		}`)
		got, err := parseExistingJSON(raw)
		if err != nil {
			t.Fatalf("parseExistingJSON failed: %v", err)
		}
		want := map[Issue]bool{
			{2026, 1}:  true,
			{2026, 2}:  true,
			{2025, 12}: true,
		}
		if !reflect.DeepEqual(got, want) {
			t.Errorf("got %v; want %v", got, want)
		}
	})

	t.Run("empty years array is valid", func(t *testing.T) {
		raw := []byte(`{"repo": "PAARA-org/PAARAgraphs", "branch": "main", "years": []}`)
		got, err := parseExistingJSON(raw)
		if err != nil {
			t.Fatalf("parseExistingJSON failed: %v", err)
		}
		if len(got) != 0 {
			t.Errorf("expected empty issues map, got %v", got)
		}
	})

	t.Run("empty file returns error", func(t *testing.T) {
		if _, err := parseExistingJSON([]byte("   \n")); err == nil {
			t.Error("expected error for empty JSON file")
		}
	})

	t.Run("malformed JSON returns error", func(t *testing.T) {
		if _, err := parseExistingJSON([]byte(`{"years": [`)); err == nil {
			t.Error("expected error for malformed JSON")
		}
	})

	t.Run("invalid year returns error", func(t *testing.T) {
		if _, err := parseExistingJSON([]byte(`{"years": [{"year": 0, "months": [1]}]}`)); err == nil {
			t.Error("expected error for year 0")
		}
	})

	t.Run("invalid month returns error", func(t *testing.T) {
		if _, err := parseExistingJSON([]byte(`{"years": [{"year": 2026, "months": [0]}]}`)); err == nil {
			t.Error("expected error for month 0")
		}
		if _, err := parseExistingJSON([]byte(`{"years": [{"year": 2026, "months": [13]}]}`)); err == nil {
			t.Error("expected error for month 13")
		}
	})
}

func TestDiffIssues(t *testing.T) {
	existing := map[Issue]bool{
		{2025, 12}: true,
		{2026, 1}:  true,
		{2026, 2}:  true,
		{2026, 3}:  false,
	}
	fetched := map[Issue]bool{
		{2025, 12}: true,
		{2026, 1}:  true,
		{2026, 6}:  true,
		{2026, 5}:  true,
		{2025, 11}: true,
		{2026, 4}:  false,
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
// JSON Formatting & Real _data/newsletters.json Byte-for-Byte Tests
// ============================================================================

func TestRenderNewsletterJSON(t *testing.T) {
	t.Run("exact deterministic single-line-months formatting", func(t *testing.T) {
		issues := map[Issue]bool{
			{2025, 12}: true,
			{2026, 6}:  true,
			{2026, 1}:  true,
			{2026, 3}:  true,
			{2025, 1}:  true,
			{1971, 4}:  true,
			{2026, 2}:  false,
		}

		got, err := renderNewsletterJSON(issues, "PAARA-org/PAARAgraphs", "main")
		if err != nil {
			t.Fatalf("renderNewsletterJSON failed: %v", err)
		}

		want := `{
  "repo": "PAARA-org/PAARAgraphs",
  "branch": "main",
  "years": [
    {
      "year": 2026,
      "months": [1, 3, 6]
    },
    {
      "year": 2025,
      "months": [1, 12]
    },
    {
      "year": 1971,
      "months": [4]
    }
  ]
}
`
		if got != want {
			t.Errorf("renderNewsletterJSON mismatch:\ngot:\n%s\nwant:\n%s", got, want)
		}

		// Must be deterministic across repeated calls.
		for i := 0; i < 10; i++ {
			again, err := renderNewsletterJSON(issues, "PAARA-org/PAARAgraphs", "main")
			if err != nil {
				t.Fatalf("repeat render failed: %v", err)
			}
			if again != got {
				t.Fatalf("non-deterministic output on iteration %d", i)
			}
		}

		// Must parse cleanly back into NewsletterData.
		var decoded NewsletterData
		if err := json.Unmarshal([]byte(got), &decoded); err != nil {
			t.Fatalf("rendered JSON failed to unmarshal: %v", err)
		}
		if decoded.Repo != "PAARA-org/PAARAgraphs" || decoded.Branch != "main" || len(decoded.Years) != 3 {
			t.Errorf("unexpected decoded struct: %+v", decoded)
		}
	})

	t.Run("errors on zero or invalid issues", func(t *testing.T) {
		if _, err := renderNewsletterJSON(map[Issue]bool{}, defaultRepo, defaultBranch); err == nil {
			t.Error("expected error for empty issues map")
		}
		if _, err := renderNewsletterJSON(map[Issue]bool{{2026, 1}: false}, defaultRepo, defaultBranch); err == nil {
			t.Error("expected error when all map values are false")
		}
		if _, err := renderNewsletterJSON(map[Issue]bool{{0, 1}: true}, defaultRepo, defaultBranch); err == nil {
			t.Error("expected error for invalid year 0")
		}
		if _, err := renderNewsletterJSON(map[Issue]bool{{2026, 13}: true}, defaultRepo, defaultBranch); err == nil {
			t.Error("expected error for invalid month 13")
		}
	})
}

func TestRenderNewsletterJSONMatchesRealDataFileByteForByte(t *testing.T) {
	realPath := filepath.Join("..", "..", "_data", "newsletters.json")
	raw, err := os.ReadFile(realPath)
	if err != nil {
		t.Fatalf("failed to read %s: %v", realPath, err)
	}
	original := string(raw)

	var data NewsletterData
	if err := json.Unmarshal(raw, &data); err != nil {
		t.Fatalf("failed to unmarshal %s: %v", realPath, err)
	}
	if data.Repo != defaultRepo || data.Branch != defaultBranch {
		t.Errorf("repo/branch = (%q, %q); want (%q, %q)", data.Repo, data.Branch, defaultRepo, defaultBranch)
	}
	if len(data.Years) == 0 {
		t.Fatalf("expected non-empty years in %s", realPath)
	}
	for i := 1; i < len(data.Years); i++ {
		if data.Years[i].Year >= data.Years[i-1].Year {
			t.Errorf("years not strictly descending at index %d: %d followed by %d", i, data.Years[i-1].Year, data.Years[i].Year)
		}
	}
	for _, y := range data.Years {
		if len(y.Months) == 0 {
			t.Errorf("year %d has empty months", y.Year)
		}
		for j := 1; j < len(y.Months); j++ {
			if y.Months[j] <= y.Months[j-1] {
				t.Errorf("months not strictly ascending for year %d: %v", y.Year, y.Months)
			}
		}
	}

	existingIssues, err := parseExistingJSON(raw)
	if err != nil {
		t.Fatalf("parseExistingJSON failed: %v", err)
	}
	if len(existingIssues) < 600 {
		t.Fatalf("expected >600 historical issues in %s, parsed %d", realPath, len(existingIssues))
	}

	rendered, err := renderNewsletterJSON(existingIssues, data.Repo, data.Branch)
	if err != nil {
		t.Fatalf("renderNewsletterJSON failed: %v", err)
	}
	if rendered != original {
		origLines := strings.Split(original, "\n")
		updLines := strings.Split(rendered, "\n")
		for i := 0; i < len(origLines) && i < len(updLines); i++ {
			if origLines[i] != updLines[i] {
				t.Fatalf("first diff at line %d:\ngot:  %q\nwant: %q", i+1, updLines[i], origLines[i])
			}
		}
		t.Fatalf("length mismatch: got %d lines, want %d lines", len(updLines), len(origLines))
	}
}

// ============================================================================
// End-to-End Update, Dry-Run, Idempotency & JSON Output Tests
// ============================================================================

const sampleNewslettersJSON = `{
  "repo": "PAARA-org/PAARAgraphs",
  "branch": "main",
  "years": [
    {
      "year": 2026,
      "months": [1, 2]
    }
  ]
}
`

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
		jsonPath := filepath.Join(tmp, "newsletters.json")
		if err := os.WriteFile(jsonPath, []byte(sampleNewslettersJSON), 0644); err != nil {
			t.Fatal(err)
		}

		var out bytes.Buffer
		opts := SyncOptions{
			File:    jsonPath,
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
		after, err := os.ReadFile(jsonPath)
		if err != nil {
			t.Fatal(err)
		}
		if string(after) != sampleNewslettersJSON {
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

	t.Run("updates file and preserves repo/branch, then idempotent rerun", func(t *testing.T) {
		tmp := t.TempDir()
		jsonPath := filepath.Join(tmp, "newsletters.json")
		if err := os.WriteFile(jsonPath, []byte(sampleNewslettersJSON), 0644); err != nil {
			t.Fatal(err)
		}

		var out1 bytes.Buffer
		opts := SyncOptions{
			File:    jsonPath,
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

		updatedBytes, err := os.ReadFile(jsonPath)
		if err != nil {
			t.Fatal(err)
		}
		wantFile := `{
  "repo": "PAARA-org/PAARAgraphs",
  "branch": "main",
  "years": [
    {
      "year": 2026,
      "months": [1, 5, 6]
    }
  ]
}
`
		if string(updatedBytes) != wantFile {
			t.Errorf("updated file mismatch:\ngot:\n%s\nwant:\n%s", string(updatedBytes), wantFile)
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

	t.Run("missing file is created gracefully (and skipped in dry-run)", func(t *testing.T) {
		tmp := t.TempDir()
		jsonPath := filepath.Join(tmp, "_data", "newsletters.json")

		// Dry-run must not create file.
		var dryOut bytes.Buffer
		opts := SyncOptions{
			File:    jsonPath,
			Repo:    "custom/repo",
			Branch:  "release",
			APIBase: "https://api.test",
			DryRun:  true,
		}
		resDry, err := runWithClient(client, opts, &dryOut, io.Discard)
		if err != nil {
			t.Fatalf("dry-run on missing file failed: %v", err)
		}
		if !resDry.Changed || len(resDry.Added) != 3 || len(resDry.Removed) != 0 {
			t.Errorf("unexpected dry-run result: %+v", resDry)
		}
		if _, err := os.Stat(jsonPath); !errors.Is(err, os.ErrNotExist) {
			t.Errorf("dry-run should not create missing file; stat err = %v", err)
		}

		// Actual run creates parent dir and writes file with custom repo/branch.
		opts.DryRun = false
		var out bytes.Buffer
		res, err := runWithClient(client, opts, &out, io.Discard)
		if err != nil {
			t.Fatalf("run on missing file failed: %v", err)
		}
		if !res.Changed || !reflect.DeepEqual(res.Added, []string{"January 2026", "May 2026", "June 2026"}) {
			t.Errorf("unexpected result: %+v", res)
		}
		written, err := os.ReadFile(jsonPath)
		if err != nil {
			t.Fatalf("expected file to be created: %v", err)
		}
		if !strings.Contains(string(written), `"repo": "custom/repo"`) || !strings.Contains(string(written), `"branch": "release"`) {
			t.Errorf("expected custom repo/branch in written file:\n%s", string(written))
		}
	})

	t.Run("formatting-only update reports changed with empty added/removed", func(t *testing.T) {
		tmp := t.TempDir()
		jsonPath := filepath.Join(tmp, "newsletters.json")
		unformatted := `{"repo":"PAARA-org/PAARAgraphs","branch":"main","years":[{"year":2026,"months":[6,1,5]}]}`
		if err := os.WriteFile(jsonPath, []byte(unformatted), 0644); err != nil {
			t.Fatal(err)
		}

		var out bytes.Buffer
		opts := SyncOptions{
			File:    jsonPath,
			Repo:    defaultRepo,
			Branch:  defaultBranch,
			APIBase: "https://api.test",
		}
		res, err := runWithClient(client, opts, &out, io.Discard)
		if err != nil {
			t.Fatalf("runWithClient failed: %v", err)
		}
		if !res.Changed || len(res.Added) != 0 || len(res.Removed) != 0 {
			t.Errorf("expected Changed=true with empty diff, got %+v", res)
		}
		if !strings.Contains(out.String(), "formatting updated") {
			t.Errorf("expected formatting updated in summary, got %q", out.String())
		}
	})

	t.Run("invalid existing JSON returns error without calling API or modifying file", func(t *testing.T) {
		tmp := t.TempDir()
		jsonPath := filepath.Join(tmp, "newsletters.json")
		corrupt := `{not valid json`
		if err := os.WriteFile(jsonPath, []byte(corrupt), 0644); err != nil {
			t.Fatal(err)
		}

		noCallClient := &mockHTTPClient{
			handler: func(req *http.Request) (*http.Response, error) {
				t.Fatal("HTTP client should not be called when existing JSON is corrupt")
				return nil, nil
			},
		}
		opts := SyncOptions{
			File:    jsonPath,
			Repo:    defaultRepo,
			Branch:  defaultBranch,
			APIBase: "https://api.test",
		}
		if _, err := runWithClient(noCallClient, opts, io.Discard, io.Discard); err == nil {
			t.Fatal("expected error for corrupt existing JSON")
		}
		after, _ := os.ReadFile(jsonPath)
		if string(after) != corrupt {
			t.Error("corrupt file was unexpectedly modified")
		}
	})

	t.Run("zero fetched issues returns error and preserves existing file", func(t *testing.T) {
		tmp := t.TempDir()
		jsonPath := filepath.Join(tmp, "newsletters.json")
		if err := os.WriteFile(jsonPath, []byte(sampleNewslettersJSON), 0644); err != nil {
			t.Fatal(err)
		}
		emptyClient := &mockHTTPClient{
			handler: func(req *http.Request) (*http.Response, error) {
				return jsonResponse(http.StatusOK, `{"truncated": false, "tree": []}`), nil
			},
		}
		opts := SyncOptions{
			File:    jsonPath,
			Repo:    defaultRepo,
			Branch:  defaultBranch,
			APIBase: "https://api.test",
		}
		if _, err := runWithClient(emptyClient, opts, io.Discard, io.Discard); err == nil {
			t.Fatal("expected error when 0 issues fetched")
		}
		after, _ := os.ReadFile(jsonPath)
		if string(after) != sampleNewslettersJSON {
			t.Error("existing file was modified despite zero-issues error")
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
		if opts.File != "_data/newsletters.json" {
			t.Errorf("default File = %q; want _data/newsletters.json", opts.File)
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
			"-file", "custom.json",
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
		if opts.File != "custom.json" || opts.Repo != "org/archive" || opts.Branch != "dev" ||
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
