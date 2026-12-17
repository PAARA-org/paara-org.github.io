// script/sync-newsletter/main.go
// Synchronizes the PAARAgraphs newsletter archive table in newsletter.md
// from the PAARA-org/PAARAgraphs GitHub repository without cloning it.
//
// Usage:
//
//	go run ./script/sync-newsletter
//	go run ./script/sync-newsletter -dry-run
//	go run ./script/sync-newsletter -json
package main

import (
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"
)

const (
	defaultFile    = "newsletter.md"
	defaultRepo    = "PAARA-org/PAARAgraphs"
	defaultBranch  = "main"
	defaultAPIBase = "https://api.github.com"
	userAgent      = "PAARA-Newsletter-Sync/1.0"
)

// HTTPClient defines the interface needed for performing HTTP requests.
// This allows easy mocking in unit tests.
type HTTPClient interface {
	Do(req *http.Request) (*http.Response, error)
}

// SyncOptions holds the configuration options for a synchronization run.
type SyncOptions struct {
	File    string
	Repo    string
	Branch  string
	Token   string
	APIBase string
	DryRun  bool
	JSON    bool
}

// SyncResult describes the outcome of a synchronization run.
type SyncResult struct {
	Changed bool     `json:"changed"`
	Added   []string `json:"added"`
	Removed []string `json:"removed"`
}

// Issue identifies a single monthly PAARAgraphs issue.
type Issue struct {
	Year  int
	Month int // 1..12
}

// String formats the issue as full month name and 4-digit year (e.g. "May 2026").
func (i Issue) String() string {
	return fmt.Sprintf("%s %04d", time.Month(i.Month).String(), i.Year)
}

type monthSpec struct {
	abbr string
	img  string
}

var months = [12]monthSpec{
	{abbr: "JAN", img: "jan"},
	{abbr: "FEB", img: "feb"},
	{abbr: "MAR", img: "mar"},
	{abbr: "APR", img: "apr"},
	{abbr: "MAY", img: "may"},
	{abbr: "JUN", img: "jun"},
	{abbr: "JUL", img: "jul"},
	{abbr: "AUG", img: "aug"},
	{abbr: "SEP", img: "sep"},
	{abbr: "OCT", img: "oct"},
	{abbr: "NOV", img: "nov"},
	{abbr: "DEC", img: "dec"},
}

var (
	issuePathRegex = regexp.MustCompile(`^(\d{4})/graph(0[1-9]|1[0-2])(\d{2})\.pdf$`)
	tableLinkRegex = regexp.MustCompile(`(?:/|\b)(\d{4})/graph(0[1-9]|1[0-2])(\d{2})\.pdf`)
	yearDirRegex   = regexp.MustCompile(`^\d{4}$`)
)

type gitTreeResponse struct {
	Truncated bool `json:"truncated"`
	Tree      []struct {
		Path string `json:"path"`
		Type string `json:"type"`
	} `json:"tree"`
}

type contentsEntry struct {
	Name string `json:"name"`
	Path string `json:"path"`
	Type string `json:"type"`
}

// ============================================================================
// Pure Parsing, Diffing & Table Generation
// ============================================================================

// parseIssuePath parses a repository-relative PDF path such as
// "2026/graph0526.pdf" into an Issue, validating that the 2-digit year suffix
// matches year % 100.
func parseIssuePath(path string) (Issue, bool) {
	m := issuePathRegex.FindStringSubmatch(path)
	if len(m) != 4 {
		return Issue{}, false
	}
	year, err1 := strconv.Atoi(m[1])
	month, err2 := strconv.Atoi(m[2])
	yy, err3 := strconv.Atoi(m[3])
	if err1 != nil || err2 != nil || err3 != nil {
		return Issue{}, false
	}
	if yy != year%100 {
		return Issue{}, false
	}
	return Issue{Year: year, Month: month}, true
}

// parseExistingTableIssues extracts the set of issues already linked in the
// existing Markdown archive table.
func parseExistingTableIssues(tableLines []string) map[Issue]bool {
	existing := make(map[Issue]bool)
	for _, line := range tableLines {
		matches := tableLinkRegex.FindAllStringSubmatch(line, -1)
		for _, m := range matches {
			if len(m) != 4 {
				continue
			}
			year, err1 := strconv.Atoi(m[1])
			month, err2 := strconv.Atoi(m[2])
			yy, err3 := strconv.Atoi(m[3])
			if err1 != nil || err2 != nil || err3 != nil || yy != year%100 {
				continue
			}
			existing[Issue{Year: year, Month: month}] = true
		}
	}
	return existing
}

// diffIssues computes added and removed issue labels, each sorted
// chronologically oldest-to-newest and always returned as non-nil slices.
func diffIssues(existing, fetched map[Issue]bool) (added, removed []string) {
	var addedIssues, removedIssues []Issue
	for issue := range fetched {
		if !existing[issue] {
			addedIssues = append(addedIssues, issue)
		}
	}
	for issue := range existing {
		if !fetched[issue] {
			removedIssues = append(removedIssues, issue)
		}
	}

	sortIssuesAsc := func(s []Issue) {
		sort.Slice(s, func(i, j int) bool {
			if s[i].Year != s[j].Year {
				return s[i].Year < s[j].Year
			}
			return s[i].Month < s[j].Month
		})
	}
	sortIssuesAsc(addedIssues)
	sortIssuesAsc(removedIssues)

	added = make([]string, 0, len(addedIssues))
	for _, issue := range addedIssues {
		added = append(added, issue.String())
	}
	removed = make([]string, 0, len(removedIssues))
	for _, issue := range removedIssues {
		removed = append(removed, issue.String())
	}
	return added, removed
}

// renderArchiveTable builds the Markdown pipe table for the archive section,
// matching the exact spacing and formatting of newsletter.md.
func renderArchiveTable(issues map[Issue]bool, repo, branch string) ([]string, error) {
	if len(issues) == 0 {
		return nil, errors.New("cannot render archive table with zero issues")
	}

	yearSet := make(map[int]bool)
	maxYear, maxMonth := 0, 0
	for issue := range issues {
		yearSet[issue.Year] = true
		if issue.Year > maxYear || (issue.Year == maxYear && issue.Month > maxMonth) {
			maxYear = issue.Year
			maxMonth = issue.Month
		}
	}

	years := make([]int, 0, len(yearSet))
	for y := range yearSet {
		years = append(years, y)
	}
	sort.Slice(years, func(i, j int) bool {
		return years[i] > years[j]
	})

	lines := make([]string, 0, len(years)+2)
	lines = append(lines,
		" |      | JAN | FEB | MAR | APR | MAY | JUN | JUL | AUG | SEP | OCT | NOV | DEC |",
		" |------|-----|-----|-----|-----|-----|-----|-----|-----|-----|-----|-----|-----|",
	)

	for _, year := range years {
		var row strings.Builder
		fmt.Fprintf(&row, " | %04d |", year)
		yy := year % 100
		for month := 1; month <= 12; month++ {
			if issues[Issue{Year: year, Month: month}] {
				spec := months[month-1]
				fmt.Fprintf(
					&row,
					` [<img src="/images/newsletter/%s.png" width="25" height="25" alt="%s">](https://docs.google.com/viewer?url=https://github.com/%s/blob/%s/%04d/graph%02d%02d.pdf?raw=true){:target="_blank"} |`,
					spec.img, spec.abbr, repo, branch, year, month, yy,
				)
			} else if year > maxYear || (year == maxYear && month > maxMonth) {
				row.WriteString(" |")
			} else {
				row.WriteString(" - |")
			}
		}
		lines = append(lines, row.String())
	}

	return lines, nil
}

// updateNewsletterContent replaces only the Markdown pipe table under the
// "## Archive" heading, preserving everything before and after it verbatim.
func updateNewsletterContent(existing string, issues map[Issue]bool, repo, branch string) (string, map[Issue]bool, error) {
	if existing == "" {
		return "", nil, errors.New("newsletter file is empty; ## Archive heading not found")
	}

	hasTrailingNewline := strings.HasSuffix(existing, "\n")
	trimmed := strings.TrimSuffix(existing, "\n")
	lines := strings.Split(trimmed, "\n")

	archiveIdx := -1
	for i, line := range lines {
		if strings.TrimSpace(line) == "## Archive" {
			archiveIdx = i
			break
		}
	}
	if archiveIdx == -1 {
		return "", nil, errors.New("## Archive heading not found")
	}

	tableStart := -1
	for i := archiveIdx + 1; i < len(lines); i++ {
		s := strings.TrimSpace(lines[i])
		if strings.HasPrefix(s, "#") {
			break
		}
		if strings.HasPrefix(s, "|") {
			tableStart = i
			break
		}
	}
	if tableStart == -1 {
		return "", nil, errors.New("markdown archive table not found under ## Archive")
	}

	tableEnd := tableStart
	for tableEnd < len(lines) && strings.HasPrefix(strings.TrimSpace(lines[tableEnd]), "|") {
		tableEnd++
	}

	existingIssues := parseExistingTableIssues(lines[tableStart:tableEnd])

	newTableLines, err := renderArchiveTable(issues, repo, branch)
	if err != nil {
		return "", nil, err
	}

	updatedLines := make([]string, 0, tableStart+len(newTableLines)+len(lines)-tableEnd)
	updatedLines = append(updatedLines, lines[:tableStart]...)
	updatedLines = append(updatedLines, newTableLines...)
	updatedLines = append(updatedLines, lines[tableEnd:]...)

	updated := strings.Join(updatedLines, "\n")
	if hasTrailingNewline {
		updated += "\n"
	}
	return updated, existingIssues, nil
}

// ============================================================================
// GitHub API Fetching
// ============================================================================

func validateRepo(repo string) error {
	parts := strings.Split(repo, "/")
	if len(parts) != 2 || parts[0] == "" || parts[1] == "" {
		return fmt.Errorf("invalid repo %q: expected owner/repo", repo)
	}
	return nil
}

func newGitHubRequest(urlStr, token string) (*http.Request, error) {
	req, err := http.NewRequest(http.MethodGet, urlStr, nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set("Accept", "application/vnd.github+json")
	req.Header.Set("User-Agent", userAgent)
	if token != "" {
		req.Header.Set("Authorization", "Bearer "+token)
	}
	return req, nil
}

func doGitHubJSON(client HTTPClient, urlStr, token string, out any) error {
	req, err := newGitHubRequest(urlStr, token)
	if err != nil {
		return err
	}

	resp, err := client.Do(req)
	if err != nil {
		return fmt.Errorf("GET %s: %w", urlStr, err)
	}
	defer resp.Body.Close()

	if resp.StatusCode != http.StatusOK {
		body, _ := io.ReadAll(io.LimitReader(resp.Body, 512))
		msg := strings.TrimSpace(string(body))
		if msg != "" {
			return fmt.Errorf("GitHub API %s returned HTTP %d: %s", urlStr, resp.StatusCode, msg)
		}
		return fmt.Errorf("GitHub API %s returned HTTP %d", urlStr, resp.StatusCode)
	}

	if err := json.NewDecoder(resp.Body).Decode(out); err != nil {
		return fmt.Errorf("decode GitHub API response from %s: %w", urlStr, err)
	}
	return nil
}

func fetchIssuesFromGitTree(client HTTPClient, apiBase, repo, branch, token string) (map[Issue]bool, bool, error) {
	urlStr := fmt.Sprintf("%s/repos/%s/git/trees/%s?recursive=1", apiBase, repo, url.PathEscape(branch))

	var treeResp gitTreeResponse
	if err := doGitHubJSON(client, urlStr, token, &treeResp); err != nil {
		return nil, false, err
	}

	if treeResp.Truncated {
		return nil, true, nil
	}

	issues := make(map[Issue]bool)
	for _, entry := range treeResp.Tree {
		if entry.Type != "blob" {
			continue
		}
		if issue, ok := parseIssuePath(entry.Path); ok {
			issues[issue] = true
		}
	}
	return issues, false, nil
}

func fetchIssuesFromContents(client HTTPClient, apiBase, repo, branch, token string) (map[Issue]bool, error) {
	refQuery := url.QueryEscape(branch)
	rootURL := fmt.Sprintf("%s/repos/%s/contents?ref=%s", apiBase, repo, refQuery)

	var rootEntries []contentsEntry
	if err := doGitHubJSON(client, rootURL, token, &rootEntries); err != nil {
		return nil, err
	}

	var yearDirs []string
	for _, entry := range rootEntries {
		if entry.Type == "dir" && yearDirRegex.MatchString(entry.Name) {
			yearDirs = append(yearDirs, entry.Name)
		}
	}
	sort.Strings(yearDirs)

	issues := make(map[Issue]bool)
	for _, yearDir := range yearDirs {
		yearURL := fmt.Sprintf("%s/repos/%s/contents/%s?ref=%s", apiBase, repo, yearDir, refQuery)
		var entries []contentsEntry
		if err := doGitHubJSON(client, yearURL, token, &entries); err != nil {
			return nil, err
		}
		for _, entry := range entries {
			if entry.Type != "file" {
				continue
			}
			path := entry.Path
			if path == "" {
				path = yearDir + "/" + entry.Name
			}
			if issue, ok := parseIssuePath(path); ok {
				issues[issue] = true
			}
		}
	}
	return issues, nil
}

func fetchIssues(client HTTPClient, opts SyncOptions, errOut io.Writer) (map[Issue]bool, error) {
	if err := validateRepo(opts.Repo); err != nil {
		return nil, err
	}
	if strings.TrimSpace(opts.Branch) == "" {
		return nil, errors.New("branch must not be empty")
	}

	apiBase := strings.TrimRight(opts.APIBase, "/")
	if apiBase == "" {
		apiBase = defaultAPIBase
	}

	issues, truncated, err := fetchIssuesFromGitTree(client, apiBase, opts.Repo, opts.Branch, opts.Token)
	if err != nil {
		return nil, err
	}
	if truncated {
		if errOut != nil {
			fmt.Fprintln(errOut, "Git tree response was truncated; falling back to Contents API...")
		}
		issues, err = fetchIssuesFromContents(client, apiBase, opts.Repo, opts.Branch, opts.Token)
		if err != nil {
			return nil, err
		}
	}

	if len(issues) == 0 {
		return nil, fmt.Errorf("no valid newsletter PDFs found in %s (branch %s)", opts.Repo, opts.Branch)
	}
	return issues, nil
}

// ============================================================================
// Pipeline & CLI Entrypoint
// ============================================================================

func formatHumanSummary(opts SyncOptions, res SyncResult, totalIssues int) string {
	if !res.Changed {
		return fmt.Sprintf("%s is already up to date (%d issues).\n", opts.File, totalIssues)
	}

	var details []string
	if len(res.Added) > 0 {
		details = append(details, "added: "+strings.Join(res.Added, ", "))
	}
	if len(res.Removed) > 0 {
		details = append(details, "removed: "+strings.Join(res.Removed, ", "))
	}
	if len(details) == 0 {
		details = append(details, "formatting updated")
	}

	if opts.DryRun {
		return fmt.Sprintf("Dry run: %s would be updated (%s).\n", opts.File, strings.Join(details, "; "))
	}
	return fmt.Sprintf("Updated %s (%s).\n", opts.File, strings.Join(details, "; "))
}

func runWithClient(client HTTPClient, opts SyncOptions, out, errOut io.Writer) (SyncResult, error) {
	info, err := os.Stat(opts.File)
	if err != nil {
		return SyncResult{}, fmt.Errorf("read %s: %w", opts.File, err)
	}
	raw, err := os.ReadFile(opts.File)
	if err != nil {
		return SyncResult{}, fmt.Errorf("read %s: %w", opts.File, err)
	}

	fetchedIssues, err := fetchIssues(client, opts, errOut)
	if err != nil {
		return SyncResult{}, err
	}

	updated, existingIssues, err := updateNewsletterContent(string(raw), fetchedIssues, opts.Repo, opts.Branch)
	if err != nil {
		return SyncResult{}, err
	}

	added, removed := diffIssues(existingIssues, fetchedIssues)
	res := SyncResult{
		Changed: updated != string(raw),
		Added:   added,
		Removed: removed,
	}

	if res.Changed && !opts.DryRun {
		mode := info.Mode().Perm()
		if mode == 0 {
			mode = 0644
		}
		if err := os.WriteFile(opts.File, []byte(updated), mode); err != nil {
			return SyncResult{}, fmt.Errorf("write %s: %w", opts.File, err)
		}
	}

	if opts.JSON {
		enc := json.NewEncoder(out)
		if err := enc.Encode(res); err != nil {
			return SyncResult{}, fmt.Errorf("encode JSON output: %w", err)
		}
	} else {
		fmt.Fprint(out, formatHumanSummary(opts, res, len(fetchedIssues)))
	}

	return res, nil
}

func parseFlags(args []string, getenv func(string) string) (SyncOptions, error) {
	fs := flag.NewFlagSet("sync-newsletter", flag.ContinueOnError)
	var opts SyncOptions
	fs.StringVar(&opts.File, "file", defaultFile, "Path to newsletter.md to read and update in-place")
	fs.StringVar(&opts.Repo, "repo", defaultRepo, "GitHub owner/repo holding the PDF archive")
	fs.StringVar(&opts.Branch, "branch", defaultBranch, "Branch in -repo")
	fs.StringVar(&opts.Token, "token", "", "Optional GitHub API token (falls back to GITHUB_TOKEN env var)")
	fs.StringVar(&opts.APIBase, "api-base", defaultAPIBase, "GitHub API base URL")
	fs.BoolVar(&opts.DryRun, "dry-run", false, "Compute changes without writing -file")
	fs.BoolVar(&opts.JSON, "json", false, "Print a single JSON summary object to stdout")

	if err := fs.Parse(args); err != nil {
		return opts, err
	}
	if opts.Token == "" && getenv != nil {
		opts.Token = getenv("GITHUB_TOKEN")
	}
	return opts, nil
}

func main() {
	opts, err := parseFlags(os.Args[1:], os.Getenv)
	if err != nil {
		if errors.Is(err, flag.ErrHelp) {
			os.Exit(0)
		}
		os.Exit(2)
	}

	client := &http.Client{Timeout: 30 * time.Second}
	if _, err := runWithClient(client, opts, os.Stdout, os.Stderr); err != nil {
		fmt.Fprintf(os.Stderr, "Error: %v\n", err)
		os.Exit(1)
	}
}
