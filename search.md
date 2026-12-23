# Search

<div id="site-search" class="site-search" data-search-manifest-url="{{ '/assets/data/search/manifest.json' | relative_url }}">
<form class="search-page-form" role="search" aria-label="Search results" action="{{ '/search.html' | relative_url }}" method="get">
<label for="search-page-input" class="search-page-label">Search the PAARA website</label>
<div class="search-page-row">
<input id="search-page-input" class="search-page-input" type="search" name="q" placeholder="Meetings, call signs, frequencies…" autocomplete="off" enterkeyhint="search" aria-describedby="search-page-hint">
<button type="submit" class="search-page-submit">Search</button>
<button type="button" class="search-page-clear" hidden>Clear</button>
</div>
<p id="search-page-hint" class="search-page-hint">Search meetings, events, setup guides and club pages. Try a topic, a call sign or a frequency.</p>
</form>
<div class="search-filters" role="group" aria-label="Filter results by section" hidden></div>
<p class="search-status" role="status" aria-live="polite"></p>
<ol class="search-results"></ol>
<nav class="search-pagination" aria-label="Search results pagination" hidden></nav>
<noscript><p class="search-noscript">Search needs JavaScript. You can still find everything from the menu.</p></noscript>
</div>
