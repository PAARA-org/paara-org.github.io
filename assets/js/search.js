/*
 * Site search.
 *
 * - Top-bar search box (every page except /search.html): shows the best
 *   matches in a dropdown below the box after two or more characters. The
 *   index is fetched only when the box is first used.
 * - /search.html: the full results page with section filters and pagination.
 * - Target pages reached with #hl=<query>: highlights matches in #main-content
 *   without loading the search index.
 *
 * Both load the index that script/build-search-index.py writes to
 * assets/data/search/ at build time and rank pages with BM25F (title,
 * headings, metadata and body fields, each with its own weight). Plain
 * JavaScript, no dependencies.
 *
 * The tokenizer must stay in step with expand_raw_token() and the scoring
 * with score_index() in script/build-search-index.py.
 */
(function () {
  "use strict";

  if (!window.fetch || !window.URL || !window.URLSearchParams) {
    return;
  }

  var MANIFEST_SUFFIX = "/assets/data/search/manifest.json";
  var PAGE_SIZE = 10;
  var OVERLAY_LIMIT = 7;
  var OVERLAY_MIN_CHARS = 2;
  var DEBOUNCE_MS = 120;
  var PREFIX_WEIGHT = 0.75;
  var FUZZY_WEIGHT = 0.55;
  var CALLSIGN_BASE_WEIGHT = 0.9;
  var MAX_PREFIX_TERMS = 40;
  var MIN_RELATIVE_SCORE = 0.03;
  var FIELDS = ["t", "h", "m", "b"];
  var MONTHS = ["January", "February", "March", "April", "May", "June", "July",
    "August", "September", "October", "November", "December"];

  // Same list as STOPWORDS in script/build-search-index.py. Two-letter ham
  // terms (am, fm, cw, hf, pl, tx, rx, tg, dx, 2m, 6m) are deliberately kept.
  var STOPWORDS = toSet(("a an and are as at be by for from has have in is it its of on or " +
    "that the to was were will with this these those but not you your our we they their " +
    "can into about more all any been being do does did had here there when where which " +
    "who what how than then them also just very some such only other over after before " +
    "between through during each most should would could").split(" "));

  var RAW_TOKEN_RE = /[a-z0-9]+(?:[.\/-][a-z0-9]+)*/g;
  var DISPLAY_TOKEN_SOURCE = "[A-Za-z0-9]+(?:[.\\/-][A-Za-z0-9]+)*";
  var FREQ_RE = /^\d{1,4}\.\d{1,4}$/;
  var CALLSIGN_SLASH_RE = /^(?=[a-z0-9]*[a-z])(?=[a-z0-9]*\d)[a-z0-9]{3,7}\/[a-z0-9]{1,4}$/;
  var FUZZY_QUERY_RE = /^[a-z]{5,}$/;
  var FUZZY_TERM_RE = /^[a-z]{4,}$/;
  var HIGHLIGHT_SKIP_TAGS = toSet([
    "SCRIPT", "STYLE", "NOSCRIPT", "TEXTAREA", "INPUT",
    "SELECT", "OPTION", "SVG", "MARK", "IFRAME", "TEMPLATE"
  ]);
  var HIGHLIGHT_SKIP_CLASSES = toSet([
    "gallery-container", "meetings-archive", "meetings-toolbar",
    "meetings-years-list", "search-highlight-bar"
  ]);

  // ---------------------------------------------------------------------
  // Tokenizer

  function toSet(list) {
    var set = Object.create(null);
    for (var i = 0; i < list.length; i++) {
      set[list[i]] = true;
    }
    return set;
  }

  function normalizeText(text) {
    return String(text || "").toLowerCase().replace(/['\u2019]s\b/g, "");
  }

  function normalizeFrequency(tok) {
    if (tok.indexOf(".") === -1) {
      return tok;
    }
    var stripped = tok.replace(/0+$/, "").replace(/\.$/, "");
    return stripped || tok;
  }

  // Mirrors expand_raw_token() in script/build-search-index.py: every index
  // token one raw token produces. Used to decide which words to highlight.
  function expandRawToken(raw) {
    var tokens = [];
    function add(tok) {
      if (tok.length < 2 || STOPWORDS[tok]) {
        return;
      }
      if (tokens.indexOf(tok) === -1) {
        tokens.push(tok);
      }
    }
    function eachPart(sep) {
      var parts = raw.split(sep);
      for (var i = 0; i < parts.length; i++) {
        if (parts[i]) {
          expandRawToken(parts[i]).forEach(add);
        }
      }
    }

    if (raw.indexOf("/") !== -1) {
      if (CALLSIGN_SLASH_RE.test(raw)) {
        var pieces = raw.split("/");
        add(raw);
        add(pieces[0]);
        if (pieces[1].length >= 2) {
          add(pieces[1]);
        }
      } else {
        eachPart("/");
      }
      return tokens;
    }
    if (FREQ_RE.test(raw)) {
      add(raw);
      add(normalizeFrequency(raw));
      var intPart = raw.split(".")[0];
      if (intPart.length >= 2) {
        add(intPart);
      }
      return tokens;
    }
    if (raw.indexOf("-") !== -1) {
      add(raw);
      add(raw.replace(/-/g, ""));
      eachPart("-");
      return tokens;
    }
    if (raw.indexOf(".") !== -1) {
      eachPart(".");
      return tokens;
    }
    add(raw);
    return tokens;
  }

  // Turns a query into term groups. Each group is one thing the user asked
  // for; its alternatives are equivalent spellings (W6REK-R / w6rekr,
  // 145.230 / 145.23) and the best-scoring one counts.
  function parseQuery(query) {
    var groups = [];
    var seen = Object.create(null);

    function pushGroup(key, alts, parts, altWeights) {
      var clean = [];
      var weights = [];
      for (var i = 0; i < alts.length; i++) {
        var alt = alts[i];
        if (alt.length >= 2 && !STOPWORDS[alt] && clean.indexOf(alt) === -1) {
          clean.push(alt);
          weights.push(altWeights ? altWeights[i] : 1);
        }
      }
      if (!clean.length || seen[key]) {
        return;
      }
      seen[key] = true;
      groups.push({ key: key, alts: clean, weights: weights, parts: parts || null });
    }

    function addRaw(raw) {
      if (raw.indexOf("/") !== -1) {
        var pieces = raw.split("/");
        // Call signs with a portable or repeater suffix (N6NFI/R, KN6YUH/P).
        if (CALLSIGN_SLASH_RE.test(raw)) {
          pushGroup(raw, [raw, pieces[0]], null, [1, CALLSIGN_BASE_WEIGHT]);
        } else {
          pieces.forEach(function (piece) { if (piece) { addRaw(piece); } });
        }
        return;
      }
      if (FREQ_RE.test(raw)) {
        var norm = normalizeFrequency(raw);
        pushGroup(norm, [raw, norm]);
        return;
      }
      if (raw.indexOf("-") !== -1) {
        var parts = raw.split("-").filter(function (part) {
          return part.length >= 2 && !STOPWORDS[part];
        });
        pushGroup(raw, [raw, raw.replace(/-/g, "")], parts);
        return;
      }
      if (raw.indexOf(".") !== -1) {
        raw.split(".").forEach(function (piece) { if (piece) { addRaw(piece); } });
        return;
      }
      pushGroup(raw, [raw]);
    }

    (normalizeText(query).match(RAW_TOKEN_RE) || []).forEach(addRaw);
    return groups;
  }

  // True when a and b differ by one insertion, deletion, substitution or
  // swap of two neighboring letters (Damerau-Levenshtein distance 1).
  function withinOneEdit(a, b) {
    if (a === b) {
      return false;
    }
    var la = a.length;
    var lb = b.length;
    if (Math.abs(la - lb) > 1) {
      return false;
    }
    var i = 0;
    while (i < la && i < lb && a.charAt(i) === b.charAt(i)) {
      i++;
    }
    if (la === lb) {
      if (a.slice(i + 1) === b.slice(i + 1)) {
        return true;
      }
      return a.charAt(i) === b.charAt(i + 1) && a.charAt(i + 1) === b.charAt(i) &&
        a.slice(i + 2) === b.slice(i + 2);
    }
    if (la > lb) {
      return a.slice(i + 1) === b.slice(i);
    }
    return a.slice(i) === b.slice(i + 1);
  }

  // ---------------------------------------------------------------------
  // Index loading (one fetch per manifest URL, shared by every widget)

  var indexCache = Object.create(null);

  function fetchJson(url) {
    return window.fetch(url, { credentials: "same-origin" }).then(function (response) {
      if (!response.ok) {
        throw new Error("HTTP " + response.status + " for " + url);
      }
      return response.json();
    });
  }

  function buildIndex(manifest, shards) {
    var docs = [];
    var inv = Object.create(null);
    var params = shards[0].params || {};
    shards.forEach(function (shard) {
      var offset = docs.length;
      (shard.docs || []).forEach(function (doc) {
        doc.lt = String(doc.t || "").toLowerCase();
        doc.lx = String(doc.x || "").toLowerCase();
        docs.push(doc);
      });
      var shardInv = shard.inv || {};
      Object.keys(shardInv).forEach(function (tok) {
        var list = shardInv[tok];
        if (offset) {
          list = list.map(function (p) { return [p[0] + offset, p[1], p[2], p[3], p[4]]; });
        }
        inv[tok] = inv[tok] ? inv[tok].concat(list) : list;
      });
    });
    var sectionLabels = Object.create(null);
    (manifest.sections || []).forEach(function (section) {
      sectionLabels[section.id] = section.label;
    });
    return {
      docs: docs,
      inv: inv,
      terms: Object.keys(inv).sort(),
      params: params,
      N: params.N || docs.length,
      sections: manifest.sections || [],
      sectionLabels: sectionLabels
    };
  }

  function loadIndex(manifestUrl) {
    var key = manifestUrl.href;
    if (!indexCache[key]) {
      indexCache[key] = fetchJson(key).then(function (manifest) {
        var shards = (manifest.shards || []).filter(function (shard) {
          return !shard.kind || shard.kind === "full";
        });
        if (!shards.length) {
          throw new Error("Search manifest lists no index shards");
        }
        return Promise.all(shards.map(function (shard) {
          return fetchJson(new URL(shard.url, manifestUrl).href);
        })).then(function (parts) {
          return buildIndex(manifest, parts);
        });
      });
      // Let a later attempt retry after a network failure.
      indexCache[key].catch(function () {
        delete indexCache[key];
      });
    }
    return indexCache[key];
  }

  // ---------------------------------------------------------------------
  // Matching and ranking

  function lowerBound(list, value) {
    var lo = 0;
    var hi = list.length;
    while (lo < hi) {
      var mid = (lo + hi) >>> 1;
      if (list[mid] < value) {
        lo = mid + 1;
      } else {
        hi = mid;
      }
    }
    return lo;
  }

  function prefixTerms(index, prefix) {
    var terms = index.terms;
    var found = [];
    for (var i = lowerBound(terms, prefix); i < terms.length; i++) {
      var term = terms[i];
      if (term.lastIndexOf(prefix, 0) !== 0) {
        break;
      }
      if (term !== prefix) {
        found.push(term);
      }
    }
    if (found.length > MAX_PREFIX_TERMS) {
      found.sort(function (a, b) { return index.inv[b].length - index.inv[a].length; });
      found.length = MAX_PREFIX_TERMS;
    }
    return found;
  }

  function fuzzyTerms(index, word) {
    var found = [];
    var terms = index.terms;
    for (var i = 0; i < terms.length; i++) {
      var term = terms[i];
      if (term.charAt(0) === word.charAt(0) && Math.abs(term.length - word.length) <= 1 &&
          FUZZY_TERM_RE.test(term) && withinOneEdit(word, term)) {
        found.push(term);
      }
    }
    return found;
  }

  // Index terms that satisfy a group, with how much each one counts.
  function resolveGroup(index, group) {
    var weights = Object.create(null);
    var exact = false;
    var any = false;
    function add(term, weight) {
      if (!weights[term] || weights[term] < weight) {
        weights[term] = weight;
      }
      any = true;
    }
    group.alts.forEach(function (alt, i) {
      if (index.inv[alt]) {
        add(alt, group.weights ? group.weights[i] : 1);
        exact = true;
      }
    });
    group.alts.forEach(function (alt) {
      if (alt.length >= 2) {
        prefixTerms(index, alt).forEach(function (term) {
          add(term, PREFIX_WEIGHT);
        });
      }
    });
    // Typo tolerance for plain words only; never for call signs or numbers.
    if (!exact && FUZZY_QUERY_RE.test(group.key)) {
      fuzzyTerms(index, group.key).forEach(function (term) { add(term, FUZZY_WEIGHT); });
    }
    return any ? weights : null;
  }

  function bm25f(index, posting, doc, termIdf) {
    var p = index.params;
    var tf = 0;
    for (var f = 0; f < FIELDS.length; f++) {
      var raw = posting[f + 1];
      if (!raw) {
        continue;
      }
      var key = FIELDS[f];
      var avg = (p.avgdl && p.avgdl[key]) || 1;
      var len = doc.l ? doc.l[f] : avg;
      var b = p.b && typeof p.b[key] === "number" ? p.b[key] : 0.75;
      var weight = p.w && typeof p.w[key] === "number" ? p.w[key] : 1;
      var norm = 1 - b + b * (len / avg);
      tf += weight * raw / (norm > 0 ? norm : 1);
    }
    var k1 = typeof p.k1 === "number" ? p.k1 : 1.2;
    return termIdf * tf * (k1 + 1) / (k1 + tf);
  }

  // Returns { hits: [{doc, score}], matched: {indexTerm: groupNumber} }.
  function search(index, query) {
    var resolved = [];
    var matched = Object.create(null);

    parseQuery(query).forEach(function (group) {
      var weights = resolveGroup(index, group);
      if (!weights && group.parts && group.parts.length) {
        // A hyphenated term that isn't in the index as a whole: look for its parts.
        group.parts.forEach(function (part) {
          var partWeights = resolveGroup(index, { key: part, alts: [part], weights: [1] });
          if (partWeights) {
            resolved.push(partWeights);
          }
        });
        return;
      }
      if (weights) {
        resolved.push(weights);
      }
    });

    var scores = Object.create(null);
    var coverage = Object.create(null);
    resolved.forEach(function (weights, groupIndex) {
      var best = Object.create(null);
      Object.keys(weights).forEach(function (term) {
        var list = index.inv[term];
        var df = list.length;
        var termIdf = Math.log(1 + (index.N - df + 0.5) / (df + 0.5));
        matched[term] = groupIndex;
        for (var i = 0; i < list.length; i++) {
          var posting = list[i];
          var doc = index.docs[posting[0]];
          if (!doc) {
            continue;
          }
          var s = weights[term] * bm25f(index, posting, doc, termIdf);
          if (!best[posting[0]] || best[posting[0]] < s) {
            best[posting[0]] = s;
          }
        }
      });
      Object.keys(best).forEach(function (docId) {
        scores[docId] = (scores[docId] || 0) + best[docId];
        coverage[docId] = (coverage[docId] || 0) + 1;
      });
    });

    var active = resolved.length;
    var phrase = String(query).replace(/\s+/g, " ").trim().toLowerCase();
    var hits = [];
    Object.keys(scores).forEach(function (key) {
      var doc = index.docs[key];
      var score = scores[key];
      // Same multipliers as score_index() in script/build-search-index.py.
      // Query words that match nothing on the site don't count against a page.
      if (active > 1) {
        var share = coverage[key] / active;
        if (share >= 1) {
          score *= 1.25;
          if (doc.lt.indexOf(phrase) !== -1) {
            score *= 1.15;
          } else if (doc.lx.indexOf(phrase) !== -1) {
            score *= 1.08;
          }
        } else {
          score *= 0.6 + 0.4 * share;
        }
      }
      score *= typeof doc.b === "number" && doc.b > 0 ? doc.b : 1;
      hits.push({ doc: doc, score: score });
    });

    hits.sort(function (a, b) {
      if (b.score !== a.score) {
        return b.score - a.score;
      }
      var da = a.doc.d || "";
      var db = b.doc.d || "";
      if (da !== db) {
        return da < db ? 1 : -1;
      }
      return String(a.doc.t || "").localeCompare(String(b.doc.t || ""));
    });

    if (hits.length) {
      var cutoff = hits[0].score * MIN_RELATIVE_SCORE;
      hits = hits.filter(function (hit) { return hit.score >= cutoff; });
    }

    return { hits: hits, matched: matched };
  }

  // ---------------------------------------------------------------------
  // Excerpts and highlighting (DOM nodes only, never innerHTML)

  function findMatches(text, matched) {
    var spans = [];
    var re = new RegExp(DISPLAY_TOKEN_SOURCE, "g");
    var m;
    while ((m = re.exec(text)) !== null) {
      var variants = expandRawToken(normalizeText(m[0]));
      for (var i = 0; i < variants.length; i++) {
        if (matched[variants[i]] !== undefined) {
          spans.push({ start: m.index, end: m.index + m[0].length, group: matched[variants[i]] });
          break;
        }
      }
    }
    return spans;
  }

  function appendHighlighted(parent, text, spans, from, to) {
    var pos = from;
    for (var i = 0; i < spans.length; i++) {
      var span = spans[i];
      if (span.end <= from || span.start >= to) {
        continue;
      }
      var start = Math.max(span.start, from);
      var end = Math.min(span.end, to);
      if (start > pos) {
        parent.appendChild(document.createTextNode(text.slice(pos, start)));
      }
      var mark = document.createElement("mark");
      mark.appendChild(document.createTextNode(text.slice(start, end)));
      parent.appendChild(mark);
      pos = end;
    }
    if (pos < to) {
      parent.appendChild(document.createTextNode(text.slice(pos, to)));
    }
  }

  function appendHighlightedText(parent, text, matched) {
    text = String(text);
    appendHighlighted(parent, text, findMatches(text, matched), 0, text.length);
  }

  // Moves fragment edges to the nearest space so words aren't cut in half.
  function snapToWords(text, from, to) {
    if (from > 0) {
      var space = text.indexOf(" ", from);
      if (space !== -1 && space - from < 15 && space + 1 < to) {
        from = space + 1;
      }
    }
    if (to < text.length) {
      var back = text.lastIndexOf(" ", to);
      if (back > from && to - back < 15) {
        to = back;
      }
    }
    while (from < to && text.charAt(from) === " ") {
      from++;
    }
    while (to > from && text.charAt(to - 1) === " ") {
      to--;
    }
    return [from, to];
  }

  // Picks up to maxCount short fragments around matches: first one for each
  // query word, then one for each different matching word (so "kn6" shows
  // several different KN6 call signs), then any other matches. The total
  // length never exceeds maxTotal characters.
  function pickFragments(text, spans, size, maxTotal, maxCount) {
    var len = text.length;
    if (!spans.length) {
      return [snapToWords(text, 0, Math.min(len, Math.min(maxTotal, size * 2)))];
    }
    var order = [];
    var seenGroup = Object.create(null);
    var seenWord = Object.create(null);
    var i;
    for (i = 0; i < spans.length; i++) {
      if (!seenGroup[spans[i].group]) {
        seenGroup[spans[i].group] = true;
        order.push(i);
        seenWord[text.slice(spans[i].start, spans[i].end).toLowerCase()] = true;
      }
    }
    for (i = 0; i < spans.length; i++) {
      var word = text.slice(spans[i].start, spans[i].end).toLowerCase();
      if (!seenWord[word]) {
        seenWord[word] = true;
        order.push(i);
      }
    }
    for (i = 0; i < spans.length; i++) {
      if (order.indexOf(i) === -1) {
        order.push(i);
      }
    }

    var picked = [];
    for (var k = 0; k < order.length && picked.length < maxCount; k++) {
      var span = spans[order[k]];
      var covered = picked.some(function (f) { return span.start >= f[0] && span.end <= f[1]; });
      if (covered) {
        continue;
      }
      var spanLen = span.end - span.start;
      var start = Math.max(0, span.start - Math.max(0, Math.floor((size - spanLen) / 3)));
      var end = Math.min(len, Math.max(span.end, start + size));
      start = Math.max(0, Math.min(start, end - size));
      picked.push([start, end]);
    }

    picked.sort(function (a, b) { return a[0] - b[0]; });
    var merged = [];
    picked.forEach(function (f) {
      var last = merged[merged.length - 1];
      if (last && f[0] <= last[1] + 3) {
        last[1] = Math.max(last[1], f[1]);
      } else {
        merged.push([f[0], f[1]]);
      }
    });

    var out = [];
    var total = 0;
    for (i = 0; i < merged.length; i++) {
      var room = maxTotal - total;
      if (room < 30) {
        break;
      }
      var from = merged[i][0];
      var to = Math.min(merged[i][1], from + room);
      var snapped = snapToWords(text, from, to);
      if (snapped[1] > snapped[0]) {
        out.push(snapped);
        total += snapped[1] - snapped[0];
      }
    }
    return out;
  }

  // Excerpt made of up to three highlighted fragments joined with " ... ".
  function buildExcerpt(doc, matched, tagName, className, size, maxTotal) {
    var text = String(doc.x || "").replace(/\s+/g, " ").trim();
    if (!text) {
      return null;
    }
    var node = document.createElement(tagName);
    node.className = className;
    var spans = findMatches(text, matched);
    var fragments = pickFragments(text, spans, size, maxTotal, 3);
    fragments.forEach(function (range, position) {
      if (position === 0 && range[0] > 0) {
        node.appendChild(document.createTextNode("\u2026 "));
      } else if (position > 0) {
        node.appendChild(document.createTextNode(" \u2026 "));
      }
      appendHighlighted(node, text, spans, range[0], range[1]);
    });
    var lastFragment = fragments[fragments.length - 1];
    if (lastFragment && lastFragment[1] < text.length) {
      node.appendChild(document.createTextNode(" \u2026"));
    }
    return node;
  }

  // ---------------------------------------------------------------------
  // Shared rendering helpers

  function manifestUrlFor(element) {
    return new URL(element.getAttribute("data-search-manifest-url") || MANIFEST_SUFFIX,
      window.location.href);
  }

  // "" on paara.org, "/<repo>" on a fork's Pages preview.
  function siteBaseFor(manifestUrl) {
    var path = manifestUrl.pathname;
    return path.slice(-MANIFEST_SUFFIX.length) === MANIFEST_SUFFIX
      ? path.slice(0, -MANIFEST_SUFFIX.length)
      : "";
  }

  function resultUrl(doc, siteBase) {
    var u = String(doc.u || "/");
    if (/^[a-z][a-z0-9+.-]*:/i.test(u) || u.lastIndexOf("//", 0) === 0) {
      return u;
    }
    return siteBase + (u.charAt(0) === "/" ? u : "/" + u);
  }

  function formatDate(value) {
    var m = /^(\d{4})(?:-(\d{2}))?(?:-(\d{2}))?$/.exec(value || "");
    if (!m) {
      return value || "";
    }
    if (m[2] && m[3]) {
      return MONTHS[parseInt(m[2], 10) - 1] + " " + parseInt(m[3], 10) + ", " + m[1];
    }
    if (m[2]) {
      return MONTHS[parseInt(m[2], 10) - 1] + " " + m[1];
    }
    return m[1];
  }

  function element(tagName, className, text) {
    var node = document.createElement(tagName);
    if (className) {
      node.className = className;
    }
    if (text) {
      node.appendChild(document.createTextNode(text));
    }
    return node;
  }

  function setClass(node, className, on) {
    var list = node.className ? node.className.split(/\s+/) : [];
    var at = list.indexOf(className);
    if (on && at === -1) {
      list.push(className);
    } else if (!on && at !== -1) {
      list.splice(at, 1);
    }
    node.className = list.join(" ");
  }

  // Section badge, date and presenter for one result.
  function buildMeta(doc, index, matched, tagName, className) {
    var label = index.sectionLabels[doc.s] || "";
    var date = formatDate(doc.d);
    if (!label && !date && !doc.p) {
      return null;
    }
    var meta = element(tagName, className);
    if (label) {
      meta.appendChild(element("span", "search-result-section", label));
    }
    if (date) {
      var time = element("time", "search-result-date", date);
      time.setAttribute("datetime", doc.d);
      meta.appendChild(time);
    }
    if (doc.p) {
      var presenter = element("span", "search-result-presenter");
      appendHighlightedText(presenter, doc.p, matched);
      meta.appendChild(presenter);
    }
    return meta;
  }

  function quoted(text) {
    return "\u201c" + text + "\u201d";
  }

  function prefersReducedMotion() {
    return !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  }

  // Builds a lightweight matcher from #hl= and optional &hlt= (no index needed).
  function buildTargetMatcher(query, hltParam) {
    var exact = Object.create(null);
    var prefixes = [];
    var groups = parseQuery(query);
    function addTerm(tok) {
      if (tok.length < 2 || STOPWORDS[tok]) {
        return;
      }
      exact[tok] = true;
      if (prefixes.indexOf(tok) === -1) {
        prefixes.push(tok);
      }
    }
    groups.forEach(function (group) {
      group.alts.forEach(addTerm);
    });
    if (hltParam) {
      String(hltParam).split(",").forEach(function (raw) {
        var tok = normalizeText(raw).trim();
        addTerm(tok);
      });
    }
    return { exact: exact, prefixes: prefixes, hasTerms: prefixes.length > 0 };
  }

  function targetMatchesWord(rawWord, matcher) {
    var variants = expandRawToken(normalizeText(rawWord));
    for (var i = 0; i < variants.length; i++) {
      var v = variants[i];
      if (matcher.exact[v]) {
        return true;
      }
      for (var p = 0; p < matcher.prefixes.length; p++) {
        if (v.lastIndexOf(matcher.prefixes[p], 0) === 0) {
          return true;
        }
      }
    }
    return false;
  }

  function buildHighlightHash(query, matched) {
    var q = String(query || "").replace(/\s+/g, " ").trim();
    if (!q) {
      return "";
    }
    var baseMatcher = buildTargetMatcher(q, "");
    var extra = [];
    if (matched) {
      var terms = Object.keys(matched).sort();
      for (var i = 0; i < terms.length && extra.length < 12; i++) {
        var term = terms[i];
        if (targetMatchesWord(term, baseMatcher)) {
          continue;
        }
        var coveredByExtra = false;
        for (var j = 0; j < extra.length; j++) {
          if (term.lastIndexOf(extra[j], 0) === 0) {
            coveredByExtra = true;
            break;
          }
        }
        if (!coveredByExtra) {
          extra.push(term);
        }
      }
    }
    var params = new URLSearchParams();
    params.set("hl", q);
    if (extra.length) {
      params.set("hlt", extra.join(","));
    }
    return "#" + params.toString();
  }

  function resultUrlWithHighlight(doc, siteBase, query, matched) {
    var url = resultUrl(doc, siteBase);
    if (!query || url.indexOf("#") !== -1) {
      return url;
    }
    return url + buildHighlightHash(query, matched);
  }

  // Returns compact page items (numbers and "...") for pagination.
  function pageNumbers(current, total) {
    var items = [];
    var i;
    if (total <= 7) {
      for (i = 1; i <= total; i++) {
        items.push(i);
      }
      return items;
    }
    if (current <= 4) {
      return [1, 2, 3, 4, 5, "...", total];
    }
    if (current >= total - 3) {
      return [1, "...", total - 4, total - 3, total - 2, total - 1, total];
    }
    return [1, "...", current - 1, current, current + 1, "...", total];
  }

  // ---------------------------------------------------------------------
  // Full results page (/search.html)

  function initPage(root) {
    var form = root.querySelector(".search-page-form");
    var input = root.querySelector(".search-page-input");
    var clearButton = root.querySelector(".search-page-clear");
    var filters = root.querySelector(".search-filters");
    var statusEl = root.querySelector(".search-status");
    var resultsEl = root.querySelector(".search-results");
    var pagination = root.querySelector(".search-pagination");
    if (!form || !input || !statusEl || !resultsEl) {
      return;
    }

    var manifestUrl = manifestUrlFor(root);
    var siteBase = siteBaseFor(manifestUrl);
    var originalTitle = document.title;
    var unavailable = "Sorry, search isn\u2019t available right now. Please try again later.";
    var index = null;
    var loadFailed = false;
    var debounceTimer = 0;
    var initial = new URLSearchParams(window.location.search);
    var initialPageRaw = initial.get("page");
    var parsedPage = parseInt(initialPageRaw, 10);
    var state = {
      query: "",
      section: initial.get("section") || "all",
      page: parsedPage > 0 ? parsedPage : 1,
      hits: [],
      visible: [],
      matched: null
    };

    function renderHit(hit) {
      var doc = hit.doc;
      var li = element("li", "search-result");
      var heading = element("h2", "search-result-heading");
      var link = element("a", "search-result-title");
      link.href = resultUrlWithHighlight(doc, siteBase, state.query, state.matched);
      appendHighlightedText(link, doc.t || doc.u || "Untitled page", state.matched);
      heading.appendChild(link);
      li.appendChild(heading);

      var meta = buildMeta(doc, index, state.matched, "p", "search-result-meta");
      if (meta) {
        li.appendChild(meta);
      }
      var excerpt = buildExcerpt(doc, state.matched, "p", "search-result-excerpt", 110, 340);
      if (excerpt) {
        li.appendChild(excerpt);
      }
      li.appendChild(element("p", "search-result-url", resultUrl(doc, siteBase)));
      return li;
    }

    function renderPagination(totalPages) {
      if (!pagination) {
        return;
      }
      pagination.textContent = "";
      if (totalPages <= 1) {
        pagination.hidden = true;
        return;
      }
      pagination.hidden = false;

      var prev = element("button", "search-page-btn search-page-prev", "Previous");
      prev.type = "button";
      prev.disabled = state.page <= 1;
      prev.setAttribute("data-page", String(Math.max(1, state.page - 1)));
      pagination.appendChild(prev);

      pageNumbers(state.page, totalPages).forEach(function (item) {
        if (item === "...") {
          var ellipsis = element("span", "search-page-ellipsis", "\u2026");
          ellipsis.setAttribute("aria-hidden", "true");
          pagination.appendChild(ellipsis);
          return;
        }
        var cls = item === state.page ? "search-page-btn is-current" : "search-page-btn";
        var btn = element("button", cls, String(item));
        btn.type = "button";
        btn.setAttribute("data-page", String(item));
        btn.setAttribute("aria-label", "Page " + item);
        if (item === state.page) {
          btn.setAttribute("aria-current", "page");
        }
        pagination.appendChild(btn);
      });

      var next = element("button", "search-page-btn search-page-next", "Next");
      next.type = "button";
      next.disabled = state.page >= totalPages;
      next.setAttribute("data-page", String(Math.min(totalPages, state.page + 1)));
      pagination.appendChild(next);
    }

    function renderCurrentPage() {
      var list = state.visible;
      var totalPages = Math.max(1, Math.ceil(list.length / PAGE_SIZE));
      if (state.page < 1) {
        state.page = 1;
      } else if (state.page > totalPages) {
        state.page = totalPages;
      }
      var start = (state.page - 1) * PAGE_SIZE;
      var end = Math.min(list.length, start + PAGE_SIZE);
      resultsEl.textContent = "";
      resultsEl.setAttribute("start", String(start + 1));
      var fragment = document.createDocumentFragment();
      for (var i = start; i < end; i++) {
        fragment.appendChild(renderHit(list[i]));
      }
      resultsEl.appendChild(fragment);
      renderPagination(totalPages);
    }

    function applySection() {
      var section = state.section;
      state.visible = section === "all"
        ? state.hits
        : state.hits.filter(function (hit) { return hit.doc.s === section; });
      renderCurrentPage();
    }

    function setStatus(text) {
      if (statusEl.textContent !== text) {
        statusEl.textContent = text;
      }
    }

    function updateStatus() {
      var q = state.query;
      if (!q) {
        setStatus("");
        return;
      }
      var total = state.hits.length;
      if (!total) {
        setStatus("No results for " + quoted(q) + ". Try fewer or different words.");
        return;
      }
      var visibleCount = state.visible.length;
      var noun = visibleCount === 1 ? "result" : "results";
      if (visibleCount > PAGE_SIZE) {
        var start = (state.page - 1) * PAGE_SIZE + 1;
        var end = Math.min(visibleCount, state.page * PAGE_SIZE);
        var rangeText = "Showing " + start + "\u2013" + end + " of " + visibleCount +
          " results for " + quoted(q);
        if (state.section !== "all") {
          setStatus(rangeText + " in " + index.sectionLabels[state.section]);
        } else {
          setStatus(rangeText);
        }
        return;
      }
      if (state.section !== "all") {
        setStatus(visibleCount + " of " + total + " " + (total === 1 ? "result" : "results") +
          " for " + quoted(q) + " in " + index.sectionLabels[state.section]);
      } else {
        setStatus(visibleCount + " " + noun + " for " + quoted(q));
      }
    }

    function renderFilters() {
      if (!filters) {
        return;
      }
      filters.textContent = "";
      if (!state.hits.length) {
        filters.hidden = true;
        return;
      }
      var counts = Object.create(null);
      state.hits.forEach(function (hit) {
        counts[hit.doc.s] = (counts[hit.doc.s] || 0) + 1;
      });
      var chips = [{ id: "all", label: "All", count: state.hits.length }];
      index.sections.forEach(function (section) {
        var count = counts[section.id] || 0;
        if (count || section.id === state.section) {
          chips.push({ id: section.id, label: section.label, count: count });
        }
      });
      chips.forEach(function (chip) {
        var button = element("button", "search-filter", chip.label + " ");
        button.type = "button";
        button.setAttribute("data-section", chip.id);
        button.setAttribute("aria-pressed", chip.id === state.section ? "true" : "false");
        button.appendChild(element("span", "search-filter-count", "(" + chip.count + ")"));
        filters.appendChild(button);
      });
      filters.hidden = chips.length <= 2 && state.section === "all";
    }

    function syncUrl() {
      var params = new URLSearchParams(window.location.search);
      if (state.query) {
        params.set("q", state.query);
      } else {
        params.delete("q");
      }
      if (state.section !== "all") {
        params.set("section", state.section);
      } else {
        params.delete("section");
      }
      if (state.query && state.page > 1) {
        params.set("page", String(state.page));
      } else {
        params.delete("page");
      }
      var qs = params.toString();
      var url = window.location.pathname + (qs ? "?" + qs : "") + window.location.hash;
      try {
        window.history.replaceState(null, "", url);
      } catch (e) {
        /* history may be unavailable (file:// previews) */
      }
      document.title = state.query ? quoted(state.query) + " \u2013 " + originalTitle : originalTitle;
    }

    function updateClearButton() {
      if (clearButton) {
        clearButton.hidden = !input.value;
      }
    }

    function run(isInitialLoad) {
      var q = input.value.replace(/\s+/g, " ").trim();
      state.query = q;
      if (!q) {
        state.hits = [];
        state.matched = Object.create(null);
        state.visible = [];
        state.page = 1;
        resultsEl.textContent = "";
        if (filters) {
          filters.hidden = true;
          filters.textContent = "";
        }
        if (pagination) {
          pagination.hidden = true;
          pagination.textContent = "";
        }
        setStatus(loadFailed ? unavailable : "");
        return;
      }
      if (loadFailed) {
        setStatus(unavailable);
        return;
      }
      if (!index) {
        setStatus("Loading search\u2026");
        return;
      }
      var result = search(index, q);
      state.hits = result.hits;
      state.matched = result.matched;
      if (state.section !== "all" && !index.sectionLabels[state.section]) {
        state.section = "all";
      }
      renderFilters();
      applySection();
      updateStatus();
      if (isInitialLoad && initialPageRaw !== null) {
        var expectedPage = state.page > 1 ? String(state.page) : null;
        if (expectedPage !== initialPageRaw) {
          syncUrl();
        }
      }
    }

    input.addEventListener("input", function () {
      updateClearButton();
      window.clearTimeout(debounceTimer);
      debounceTimer = window.setTimeout(function () {
        state.page = 1;
        run(false);
        syncUrl();
      }, DEBOUNCE_MS);
    });

    form.addEventListener("submit", function (event) {
      event.preventDefault();
      window.clearTimeout(debounceTimer);
      state.page = 1;
      run(false);
      syncUrl();
    });

    if (clearButton) {
      clearButton.addEventListener("click", function () {
        window.clearTimeout(debounceTimer);
        input.value = "";
        updateClearButton();
        state.section = "all";
        state.page = 1;
        run(false);
        syncUrl();
        input.focus();
      });
    }

    if (filters) {
      filters.addEventListener("click", function (event) {
        var button = event.target.closest ? event.target.closest(".search-filter") : null;
        if (!button || !filters.contains(button)) {
          return;
        }
        state.section = button.getAttribute("data-section") || "all";
        state.page = 1;
        Array.prototype.forEach.call(filters.querySelectorAll(".search-filter"), function (chip) {
          chip.setAttribute("aria-pressed", chip === button ? "true" : "false");
        });
        applySection();
        updateStatus();
        syncUrl();
      });
    }

    if (pagination) {
      pagination.addEventListener("click", function (event) {
        var button = event.target.closest ? event.target.closest(".search-page-btn") : null;
        if (!button || !pagination.contains(button) || button.disabled) {
          return;
        }
        var targetPage = parseInt(button.getAttribute("data-page"), 10);
        if (!targetPage || targetPage === state.page) {
          return;
        }
        state.page = targetPage;
        renderCurrentPage();
        updateStatus();
        syncUrl();
        if (root.scrollIntoView) {
          root.scrollIntoView({
            behavior: prefersReducedMotion() ? "auto" : "smooth",
            block: "start"
          });
        }
        statusEl.setAttribute("tabindex", "-1");
        try {
          statusEl.focus({ preventScroll: true });
        } catch (e) {
          statusEl.focus();
        }
      });
    }

    input.value = initial.get("q") || "";
    updateClearButton();
    run(false);

    loadIndex(manifestUrl).then(function (loaded) {
      index = loaded;
      run(true);
    }, function () {
      loadFailed = true;
      run(false);
    });
  }

  // ---------------------------------------------------------------------
  // Top-bar search box with a results dropdown (ARIA combobox + listbox)

  function initWidget(widget) {
    var form = widget.querySelector("form");
    var input = widget.querySelector("input[type=\"search\"]") || widget.querySelector("input");
    if (!form || !input) {
      return;
    }

    var manifestUrl = manifestUrlFor(widget);
    var siteBase = siteBaseFor(manifestUrl);
    var idBase = input.id || "top-search-input";
    var index = null;
    var loading = false;
    var failed = false;
    var debounceTimer = 0;
    var options = [];
    var active = -1;
    var pointerInside = false;
    var pointerTimer = 0;

    var overlay = element("div", "site-search-overlay");
    overlay.id = idBase.replace(/-input$/, "") + "-overlay";
    overlay.hidden = true;
    var list = element("div", "site-search-overlay-list");
    list.id = idBase.replace(/-input$/, "") + "-results";
    list.setAttribute("role", "listbox");
    list.setAttribute("aria-label", "Search results");
    var empty = element("p", "site-search-overlay-empty");
    empty.hidden = true;
    var footer = element("div", "site-search-overlay-footer");
    var seeAll = element("a", "site-search-see-all");
    footer.appendChild(seeAll);
    overlay.appendChild(list);
    overlay.appendChild(empty);
    overlay.appendChild(footer);
    var status = element("p", "sr-only");
    status.id = idBase.replace(/-input$/, "") + "-status";
    status.setAttribute("role", "status");
    status.setAttribute("aria-live", "polite");
    widget.appendChild(overlay);
    widget.appendChild(status);

    input.setAttribute("role", "combobox");
    input.setAttribute("aria-autocomplete", "list");
    input.setAttribute("aria-expanded", "false");
    input.setAttribute("aria-controls", list.id);

    function currentQuery() {
      return input.value.replace(/\s+/g, " ").trim();
    }

    function longEnough(q) {
      return q.replace(/\s/g, "").length >= OVERLAY_MIN_CHARS;
    }

    function hasFocus() {
      return widget.contains(document.activeElement);
    }

    function setStatus(text) {
      if (status.textContent !== text) {
        status.textContent = text;
      }
    }

    function setActive(next) {
      if (options[active]) {
        setClass(options[active], "is-active", false);
        options[active].setAttribute("aria-selected", "false");
      }
      active = options[next] ? next : -1;
      if (active === -1) {
        input.removeAttribute("aria-activedescendant");
        return;
      }
      var option = options[active];
      setClass(option, "is-active", true);
      option.setAttribute("aria-selected", "true");
      input.setAttribute("aria-activedescendant", option.id);
      if (option.scrollIntoView) {
        option.scrollIntoView({ block: "nearest" });
      }
    }

    function open() {
      overlay.hidden = false;
      input.setAttribute("aria-expanded", "true");
    }

    function close() {
      setActive(-1);
      overlay.hidden = true;
      input.setAttribute("aria-expanded", "false");
      setStatus("");
    }

    function seeAllUrl(q) {
      var url = new URL(form.getAttribute("action") || siteBase + "/search.html", window.location.href);
      url.search = "?" + new URLSearchParams({ q: q }).toString();
      return url.href;
    }

    function showMessage(text) {
      setActive(-1);
      options = [];
      list.textContent = "";
      list.hidden = true;
      footer.hidden = true;
      empty.textContent = text;
      empty.hidden = false;
    }

    function renderOption(hit, position, query, matched) {
      var doc = hit.doc;
      var option = element("a", "site-search-option");
      option.id = list.id + "-" + position;
      option.href = resultUrlWithHighlight(doc, siteBase, query, matched);
      option.setAttribute("role", "option");
      option.setAttribute("aria-selected", "false");
      option.setAttribute("tabindex", "-1");
      var title = element("span", "site-search-option-title");
      appendHighlightedText(title, doc.t || doc.u || "Untitled page", matched);
      option.appendChild(title);
      var meta = buildMeta(doc, index, matched, "span", "site-search-option-meta");
      if (meta) {
        option.appendChild(meta);
      }
      var excerpt = buildExcerpt(doc, matched, "span", "site-search-option-excerpt", 85, 260);
      if (excerpt) {
        option.appendChild(excerpt);
      }
      return option;
    }

    function render(q, result) {
      var hits = result.hits;
      if (!hits.length) {
        showMessage("No results found for " + quoted(q) + ".");
        setStatus("No results for " + quoted(q) + ".");
        return;
      }
      setActive(-1);
      list.textContent = "";
      options = [];
      var shown = hits.slice(0, OVERLAY_LIMIT);
      shown.forEach(function (hit, position) {
        var option = renderOption(hit, position, q, result.matched);
        options.push(option);
        list.appendChild(option);
      });
      list.hidden = false;
      empty.hidden = true;
      footer.hidden = false;
      seeAll.textContent = "";
      seeAll.appendChild(document.createTextNode(
        "See all " + hits.length + (hits.length === 1 ? " result " : " results ")));
      var arrow = element("span", "", "\u2192");
      arrow.setAttribute("aria-hidden", "true");
      seeAll.appendChild(arrow);
      seeAll.href = seeAllUrl(q);
      setStatus(hits.length === 1
        ? "1 result. Use the down arrow key to select it."
        : "Showing " + shown.length + " of " + hits.length +
          " results. Use the up and down arrow keys to choose one.");
    }

    function update() {
      var q = currentQuery();
      if (!longEnough(q)) {
        close();
        setStatus("");
        return;
      }
      if (!hasFocus()) {
        return;
      }
      open();
      if (failed) {
        showMessage("Sorry, search isn\u2019t available right now.");
        setStatus("Search isn\u2019t available right now.");
        return;
      }
      if (!index) {
        showMessage("Loading search\u2026");
        ensureIndex();
        return;
      }
      render(q, search(index, q));
    }

    function ensureIndex() {
      if (index || loading) {
        return;
      }
      loading = true;
      failed = false;
      loadIndex(manifestUrl).then(function (loaded) {
        index = loaded;
        loading = false;
        update();
      }, function () {
        failed = true;
        loading = false;
        update();
      });
    }

    input.addEventListener("focus", function () {
      ensureIndex();
      if (longEnough(currentQuery())) {
        update();
      }
    });

    input.addEventListener("input", function () {
      ensureIndex();
      window.clearTimeout(debounceTimer);
      debounceTimer = window.setTimeout(update, DEBOUNCE_MS);
    });

    input.addEventListener("keydown", function (event) {
      var key = event.key;
      if (key === "ArrowDown" || key === "Down") {
        event.preventDefault();
        if (overlay.hidden) {
          window.clearTimeout(debounceTimer);
          update();
        }
        if (!overlay.hidden && options.length) {
          setActive(active + 1 < options.length ? active + 1 : 0);
        }
      } else if (key === "ArrowUp" || key === "Up") {
        if (!options.length || overlay.hidden) {
          return;
        }
        event.preventDefault();
        if (active === -1) {
          setActive(options.length - 1);
        } else {
          setActive(active - 1);
        }
      } else if (key === "Enter") {
        if (!overlay.hidden && options[active]) {
          event.preventDefault();
          window.location.assign(options[active].href);
        }
      } else if (key === "Escape" || key === "Esc") {
        if (!overlay.hidden) {
          event.preventDefault();
          close();
          input.focus();
        }
      }
    });

    // Escape from the "See all" link (reached with Tab) also closes the list.
    overlay.addEventListener("keydown", function (event) {
      if (event.key === "Escape" || event.key === "Esc") {
        event.preventDefault();
        close();
        input.focus();
      }
    });

    // Clicking a result in Safari doesn't focus the link, so remember that the
    // pointer went down inside the widget and don't close on that blur.
    widget.addEventListener("mousedown", function () {
      pointerInside = true;
      window.clearTimeout(pointerTimer);
      pointerTimer = window.setTimeout(function () { pointerInside = false; }, 600);
    });

    widget.addEventListener("focusout", function () {
      window.setTimeout(function () {
        if (!pointerInside && !hasFocus()) {
          close();
        }
      }, 0);
    });

    document.addEventListener("mousedown", function (event) {
      if (!overlay.hidden && !widget.contains(event.target)) {
        close();
      }
    });

    document.addEventListener("touchstart", function (event) {
      if (!overlay.hidden && !widget.contains(event.target)) {
        close();
      }
    });
  }

  // ---------------------------------------------------------------------
  // In-page match highlighting via #hl=<query> (zero index fetch)

  function hasSkipClass(el) {
    var cls = el.className;
    if (!cls || typeof cls !== "string") {
      return false;
    }
    var parts = cls.split(/\s+/);
    for (var i = 0; i < parts.length; i++) {
      if (HIGHLIGHT_SKIP_CLASSES[parts[i]]) {
        return true;
      }
    }
    return false;
  }

  function isIgnoredForHighlight(node, main) {
    var el = node.parentNode;
    while (el && el !== main) {
      if (el.nodeType === 1) {
        if (HIGHLIGHT_SKIP_TAGS[String(el.tagName || "").toUpperCase()]) {
          return true;
        }
        if (el.id === "markdown-toc") {
          return true;
        }
        if (el.getAttribute && el.getAttribute("data-search-ignore") !== null) {
          return true;
        }
        if (hasSkipClass(el)) {
          return true;
        }
      }
      el = el.parentNode;
    }
    return false;
  }

  function openAncestorDetails(node, main) {
    var el = node.parentNode;
    while (el && el !== main) {
      if (el.nodeType === 1 && String(el.tagName || "").toUpperCase() === "DETAILS") {
        if (!el.open) {
          el.open = true;
        }
      }
      el = el.parentNode;
    }
  }

  function findTargetSpans(text, matcher) {
    var spans = [];
    var re = new RegExp(DISPLAY_TOKEN_SOURCE, "g");
    var m;
    while ((m = re.exec(text)) !== null) {
      if (targetMatchesWord(m[0], matcher)) {
        spans.push({ start: m.index, end: m.index + m[0].length });
      }
    }
    return spans;
  }

  function initTargetHighlight() {
    var main = document.getElementById("main-content");
    if (!main || !document.createTreeWalker) {
      return;
    }

    var activeMarks = [];
    var activeBar = null;
    var activeIndex = -1;

    function unwrapHighlights(stripHash) {
      var parents = [];
      for (var i = 0; i < activeMarks.length; i++) {
        var mark = activeMarks[i];
        var parent = mark.parentNode;
        if (!parent) {
          continue;
        }
        while (mark.firstChild) {
          parent.insertBefore(mark.firstChild, mark);
        }
        parent.removeChild(mark);
        if (parents.indexOf(parent) === -1) {
          parents.push(parent);
        }
      }
      parents.forEach(function (parent) {
        if (parent.normalize) {
          parent.normalize();
        }
      });
      activeMarks = [];
      activeIndex = -1;
      if (activeBar && activeBar.parentNode) {
        activeBar.parentNode.removeChild(activeBar);
      }
      activeBar = null;
      if (stripHash) {
        try {
          window.history.replaceState(null, "", window.location.pathname + window.location.search);
        } catch (e) {
          /* history may be unavailable (file:// previews) */
        }
      }
    }

    function applyFromHash() {
      unwrapHighlights(false);
      var rawHash = window.location.hash || "";
      if (rawHash.charAt(0) === "#") {
        rawHash = rawHash.slice(1);
      }
      if (!rawHash || rawHash.indexOf("hl=") === -1) {
        return;
      }
      var params = new URLSearchParams(rawHash);
      var query = (params.get("hl") || "").replace(/\s+/g, " ").trim();
      if (!query) {
        return;
      }
      var matcher = buildTargetMatcher(query, params.get("hlt") || "");
      if (!matcher.hasTerms) {
        return;
      }

      var showText = (window.NodeFilter && window.NodeFilter.SHOW_TEXT) || 4;
      var walker = document.createTreeWalker(main, showText);
      var textNodes = [];
      var current;
      while ((current = walker.nextNode())) {
        if (!isIgnoredForHighlight(current, main)) {
          textNodes.push(current);
        }
      }

      var marks = [];
      for (var i = 0; i < textNodes.length; i++) {
        var node = textNodes[i];
        var text = node.nodeValue || node.data || "";
        if (!text) {
          continue;
        }
        var spans = findTargetSpans(text, matcher);
        if (!spans.length) {
          continue;
        }
        var parent = node.parentNode;
        if (!parent) {
          continue;
        }
        var fragment = document.createDocumentFragment();
        var pos = 0;
        for (var s = 0; s < spans.length; s++) {
          var span = spans[s];
          if (span.start > pos) {
            fragment.appendChild(document.createTextNode(text.slice(pos, span.start)));
          }
          var mark = document.createElement("mark");
          mark.className = "search-page-hit";
          mark.appendChild(document.createTextNode(text.slice(span.start, span.end)));
          fragment.appendChild(mark);
          marks.push(mark);
          pos = span.end;
        }
        if (pos < text.length) {
          fragment.appendChild(document.createTextNode(text.slice(pos)));
        }
        parent.insertBefore(fragment, node);
        parent.removeChild(node);
      }

      if (!marks.length) {
        return;
      }
      activeMarks = marks;
      marks.forEach(function (m) { openAncestorDetails(m, main); });

      var bar = element("div", "search-highlight-bar");
      bar.setAttribute("role", "region");
      bar.setAttribute("aria-label", "Search match highlights");

      var summary = element("span", "search-highlight-summary");
      summary.setAttribute("role", "status");
      summary.setAttribute("aria-live", "polite");
      bar.appendChild(summary);

      var actions = element("div", "search-highlight-actions");
      var prevBtn = element("button", "search-highlight-btn search-highlight-prev", "Previous");
      prevBtn.type = "button";
      prevBtn.disabled = marks.length <= 1;

      var nextBtn = element("button", "search-highlight-btn search-highlight-next", "Next");
      nextBtn.type = "button";
      nextBtn.disabled = marks.length <= 1;

      var clearBtn = element("button", "search-highlight-btn search-highlight-clear", "Clear");
      clearBtn.type = "button";

      actions.appendChild(prevBtn);
      actions.appendChild(nextBtn);
      actions.appendChild(clearBtn);
      bar.appendChild(actions);

      // Insert after leading <hr> inside #main-content if present, else at top.
      var firstEl = main.firstElementChild || main.firstChild;
      if (firstEl && firstEl.nodeType === 1 && String(firstEl.tagName || "").toUpperCase() === "HR") {
        main.insertBefore(bar, firstEl.nextSibling || null);
      } else {
        main.insertBefore(bar, main.firstChild);
      }
      activeBar = bar;

      function selectMark(idx, shouldScroll) {
        if (activeMarks[activeIndex]) {
          setClass(activeMarks[activeIndex], "search-page-hit-active", false);
        }
        var total = activeMarks.length;
        activeIndex = ((idx % total) + total) % total;
        var target = activeMarks[activeIndex];
        openAncestorDetails(target, main);
        setClass(target, "search-page-hit-active", true);
        var noun = total === 1 ? "match" : "matches";
        summary.textContent = total + " " + noun + " for " + quoted(query) +
          " (" + (activeIndex + 1) + " of " + total + ")";
        if (shouldScroll && target.scrollIntoView) {
          target.scrollIntoView({
            behavior: prefersReducedMotion() ? "auto" : "smooth",
            block: "center"
          });
        }
      }

      prevBtn.addEventListener("click", function () {
        selectMark(activeIndex - 1, true);
      });
      nextBtn.addEventListener("click", function () {
        selectMark(activeIndex + 1, true);
      });
      clearBtn.addEventListener("click", function () {
        unwrapHighlights(true);
      });

      selectMark(0, true);
    }

    applyFromHash();
    if (window.addEventListener) {
      window.addEventListener("hashchange", applyFromHash);
    }
  }

  // ---------------------------------------------------------------------
  // Start

  function init() {
    var page = document.getElementById("site-search");
    if (page) {
      initPage(page);
    } else {
      initTargetHighlight();
    }
    Array.prototype.forEach.call(document.querySelectorAll(".site-search-widget"), initWidget);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
