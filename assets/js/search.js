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

  function escapeRegExp(str) {
    return String(str).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  }

  // Extracts term groups from a single raw unquoted token/chunk. Each group's
  // alternatives are equivalent spellings (W6REK-R / w6rekr, 145.230 / 145.23).
  function extractTermGroups(rawText, exactOnly) {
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
      groups.push({
        key: key,
        alts: clean,
        weights: weights,
        parts: parts || null,
        exactOnly: !!exactOnly
      });
    }

    function addRaw(raw) {
      if (raw.indexOf("/") !== -1) {
        var pieces = raw.split("/");
        // Call signs with a portable or repeater suffix (N6NFI/R, KN6YUH/P).
        if (CALLSIGN_SLASH_RE.test(raw)) {
          if (exactOnly) {
            pushGroup(raw, [raw], null, [1]);
          } else {
            pushGroup(raw, [raw, pieces[0]], null, [1, CALLSIGN_BASE_WEIGHT]);
          }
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

    (normalizeText(rawText).match(RAW_TOKEN_RE) || []).forEach(addRaw);
    return groups;
  }

  function buildPhraseSpec(rawPhrase) {
    var words = normalizeText(rawPhrase).match(/[a-z0-9]+/g) || [];
    if (!words.length) {
      return null;
    }
    var wordPattern = words.map(function (w) {
      return escapeRegExp(w) + "(?:['\\u2019]s)?";
    }).join("[^A-Za-z0-9]+");
    return {
      raw: rawPhrase,
      words: words,
      normRegex: new RegExp("(^|[^a-z0-9])" + words.map(escapeRegExp).join("[^a-z0-9]+") + "(?=$|[^a-z0-9])"),
      displayPattern: "(^|[^A-Za-z0-9])(" + wordPattern + ")(?=$|[^A-Za-z0-9])",
      groups: extractTermGroups(rawPhrase, true)
    };
  }

  function phraseMatchesDoc(doc, normRegex) {
    return normRegex.test(doc.lt) ||
      (doc.lp && normRegex.test(doc.lp)) ||
      normRegex.test(doc.lx);
  }

  // Parses query syntax: "exact phrase", -exclude / -"excluded phrase",
  // standalone OR / AND, and default AND conjunction across clauses.
  function parseBooleanQuery(query) {
    var s = String(query || "");
    var len = s.length;
    var pos = 0;
    var lexemes = [];
    var explicitAnd = false;
    var hasQuotedPhrase = false;

    while (pos < len) {
      while (pos < len && /\s/.test(s.charAt(pos))) {
        pos++;
      }
      if (pos >= len) {
        break;
      }
      var atBoundary = pos === 0 || /\s/.test(s.charAt(pos - 1));
      var negated = false;
      if (atBoundary && s.charAt(pos) === "-" && pos + 1 < len &&
          /[A-Za-z0-9"\u201c\u201d]/.test(s.charAt(pos + 1))) {
        negated = true;
        pos++;
      }
      var ch = s.charAt(pos);
      if (ch === "\"" || ch === "\u201c" || ch === "\u201d") {
        pos++;
        var startQ = pos;
        var closed = false;
        while (pos < len) {
          var c = s.charAt(pos);
          if (c === "\"" || c === "\u201d" || c === "\u201c") {
            closed = true;
            pos++;
            break;
          }
          pos++;
        }
        var inner = s.slice(startQ, closed ? pos - 1 : pos);
        var trimmedInner = inner.replace(/\s+/g, " ").trim();
        if (!closed && trimmedInner.length < 2) {
          if (trimmedInner && !negated) {
            lexemes.push({ type: "term", raw: trimmedInner, negated: false });
          }
          continue;
        }
        if (trimmedInner) {
          hasQuotedPhrase = true;
          lexemes.push({ type: "phrase", raw: trimmedInner, negated: negated });
        }
        continue;
      }
      var startT = pos;
      while (pos < len && !/\s/.test(s.charAt(pos)) &&
             s.charAt(pos) !== "\"" && s.charAt(pos) !== "\u201c" && s.charAt(pos) !== "\u201d") {
        pos++;
      }
      var chunk = s.slice(startT, pos);
      if (!chunk) {
        pos++;
        continue;
      }
      if (!negated && chunk.toLowerCase() === "or") {
        lexemes.push({ type: "or" });
        continue;
      }
      if (!negated && chunk.toLowerCase() === "and") {
        if (chunk === "AND") {
          explicitAnd = true;
        }
        lexemes.push({ type: "and" });
        continue;
      }
      lexemes.push({ type: "term", raw: chunk, negated: negated });
    }

    var clauses = [];
    var excludeTerms = [];
    var excludePhrases = [];
    var positivePhrases = [];
    var positiveGroups = [];
    var seenStandalone = Object.create(null);
    var wantOr = false;

    for (var i = 0; i < lexemes.length; i++) {
      var lex = lexemes[i];
      if (lex.type === "or") {
        if (clauses.length > 0) {
          wantOr = true;
        }
        continue;
      }
      if (lex.type === "and") {
        wantOr = false;
        continue;
      }
      if (lex.type === "phrase") {
        var pSpec = buildPhraseSpec(lex.raw);
        if (!pSpec) {
          continue;
        }
        if (lex.negated) {
          excludePhrases.push(pSpec);
          continue;
        }
        positivePhrases.push(pSpec);
        var pBranch = { kind: "phrase", phrase: pSpec };
        if (wantOr && clauses.length > 0) {
          clauses[clauses.length - 1].branches.push(pBranch);
          wantOr = false;
        } else {
          clauses.push({ branches: [pBranch] });
        }
        continue;
      }
      // lex.type === "term"
      if (lex.negated) {
        var exGroups = extractTermGroups(lex.raw, true);
        for (var e = 0; e < exGroups.length; e++) {
          excludeTerms.push(exGroups[e]);
        }
        continue;
      }
      var tGroups = extractTermGroups(lex.raw, false);
      if (!tGroups.length) {
        continue;
      }
      // Check if next lexeme is "or": if so, do not skip as duplicate standalone
      var nextIsOr = i + 1 < lexemes.length && lexemes[i + 1].type === "or";
      for (var g = 0; g < tGroups.length; g++) {
        var grp = tGroups[g];
        positiveGroups.push(grp);
        var gBranch = { kind: "group", group: grp };
        if (g === 0 && wantOr && clauses.length > 0) {
          var prevBranches = clauses[clauses.length - 1].branches;
          var dupInOr = prevBranches.some(function (b) {
            return b.kind === "group" && b.group.key === grp.key;
          });
          if (!dupInOr) {
            prevBranches.push(gBranch);
          }
          wantOr = false;
        } else {
          if (!nextIsOr && seenStandalone[grp.key]) {
            continue;
          }
          if (!nextIsOr) {
            seenStandalone[grp.key] = true;
          }
          clauses.push({ branches: [gBranch] });
        }
      }
    }

    return {
      clauses: clauses,
      excludeTerms: excludeTerms,
      excludePhrases: excludePhrases,
      positivePhrases: positivePhrases,
      positiveGroups: positiveGroups,
      explicitAnd: explicitAnd,
      hasQuotedPhrase: hasQuotedPhrase
    };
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
  var indexListeners = Object.create(null);

  function fetchJson(url) {
    return window.fetch(url, { credentials: "same-origin" }).then(function (response) {
      if (!response.ok) {
        throw new Error("HTTP " + response.status + " for " + url);
      }
      return response.json();
    });
  }

  function cloneDoc(doc, avgdl) {
    var copy = {};
    var keys = Object.keys(doc);
    for (var i = 0; i < keys.length; i++) {
      copy[keys[i]] = doc[keys[i]];
    }
    copy.lt = normalizeText(doc.t || "");
    copy.lp = normalizeText(doc.p || "");
    copy.lx = normalizeText(doc.x || "");
    copy._avgdl = avgdl;
    return copy;
  }

  function buildIndex(manifest, shards, deferredPending) {
    var docs = [];
    var inv = Object.create(null);
    var params = (shards[0] && shards[0].params) || {};
    shards.forEach(function (shard) {
      var offset = docs.length;
      var shardAvgdl = (shard.params && shard.params.avgdl) || params.avgdl;
      (shard.docs || []).forEach(function (doc) {
        docs.push(cloneDoc(doc, shardAvgdl));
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
      N: docs.length,
      sections: manifest.sections || [],
      sectionLabels: sectionLabels,
      deferredPending: !!deferredPending
    };
  }

  function onIndexUpdate(manifestUrl, listener) {
    var key = manifestUrl.href;
    if (!indexListeners[key]) {
      indexListeners[key] = [];
    }
    if (indexListeners[key].indexOf(listener) === -1) {
      indexListeners[key].push(listener);
    }
  }

  function notifyIndexUpdate(key, updatedIndex) {
    var list = indexListeners[key];
    if (!list) {
      return;
    }
    for (var i = 0; i < list.length; i++) {
      list[i](updatedIndex);
    }
  }

  function loadIndex(manifestUrl) {
    var key = manifestUrl.href;
    if (!indexCache[key]) {
      indexCache[key] = fetchJson(key).then(function (manifest) {
        var allShards = manifest.shards || [];
        var fullShards = allShards.filter(function (shard) {
          return !shard.kind || shard.kind === "full";
        });
        var deferredShards = allShards.filter(function (shard) {
          return shard.kind === "deferred";
        });
        if (!fullShards.length) {
          throw new Error("Search manifest lists no index shards");
        }
        return Promise.all(fullShards.map(function (shard) {
          return fetchJson(new URL(shard.url, manifestUrl).href);
        })).then(function (fullParts) {
          var initialIndex = buildIndex(manifest, fullParts, deferredShards.length > 0);
          if (deferredShards.length) {
            var loadedDeferred = [];
            var loadNextDeferred = function (idx) {
              if (idx >= deferredShards.length) {
                return;
              }
              var isLast = idx === deferredShards.length - 1;
              var shardUrl = new URL(deferredShards[idx].url, manifestUrl).href;
              fetchJson(shardUrl).then(function (part) {
                loadedDeferred.push(part);
                var updated = buildIndex(manifest, fullParts.concat(loadedDeferred), !isLast);
                indexCache[key] = Promise.resolve(updated);
                notifyIndexUpdate(key, updated);
                loadNextDeferred(idx + 1);
              }, function () {
                if (isLast) {
                  var settled = buildIndex(manifest, fullParts.concat(loadedDeferred), false);
                  indexCache[key] = Promise.resolve(settled);
                  notifyIndexUpdate(key, settled);
                } else {
                  loadNextDeferred(idx + 1);
                }
              });
            };
            loadNextDeferred(0);
          }
          return initialIndex;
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
    if (group.exactOnly) {
      return any ? weights : null;
    }
    group.alts.forEach(function (alt) {
      if (alt.length >= 2) {
        prefixTerms(index, alt).forEach(function (term) {
          add(term, PREFIX_WEIGHT);
        });
      }
    });
    // Typo tolerance for plain words only; never for call signs, numbers or quotes.
    if (!exact && FUZZY_QUERY_RE.test(group.key)) {
      fuzzyTerms(index, group.key).forEach(function (term) { add(term, FUZZY_WEIGHT); });
    }
    return any ? weights : null;
  }

  function bm25f(index, posting, doc, termIdf) {
    var p = index.params;
    var docAvgdl = doc._avgdl || p.avgdl;
    var tf = 0;
    for (var f = 0; f < FIELDS.length; f++) {
      var raw = posting[f + 1];
      if (!raw) {
        continue;
      }
      var key = FIELDS[f];
      var avg = (docAvgdl && docAvgdl[key]) || 1;
      var len = doc.l ? doc.l[f] : avg;
      var b = p.b && typeof p.b[key] === "number" ? p.b[key] : 0.75;
      var weight = p.w && typeof p.w[key] === "number" ? p.w[key] : 1;
      var norm = 1 - b + b * (len / avg);
      tf += weight * raw / (norm > 0 ? norm : 1);
    }
    var k1 = typeof p.k1 === "number" ? p.k1 : 1.2;
    return termIdf * tf * (k1 + 1) / (k1 + tf);
  }

  function scoreWeightsMap(index, weights, excludedDocs) {
    var best = Object.create(null);
    var terms = [];
    Object.keys(weights).forEach(function (term) {
      var list = index.inv[term];
      if (!list) {
        return;
      }
      var df = list.length;
      var termIdf = Math.log(1 + (index.N - df + 0.5) / (df + 0.5));
      terms.push(term);
      for (var i = 0; i < list.length; i++) {
        var posting = list[i];
        var docId = posting[0];
        if (excludedDocs[docId]) {
          continue;
        }
        var doc = index.docs[docId];
        if (!doc) {
          continue;
        }
        var s = weights[term] * bm25f(index, posting, doc, termIdf);
        if (!best[docId] || best[docId] < s) {
          best[docId] = s;
        }
      }
    });
    return { scores: best, terms: terms };
  }

  function buildExcludedDocs(index, parsed) {
    var excluded = Object.create(null);
    var fallbackPhrases = parsed.excludePhrases.slice();

    parsed.excludeTerms.forEach(function (exGroup) {
      var foundInInv = false;
      exGroup.alts.forEach(function (alt) {
        var list = index.inv[alt];
        if (list) {
          foundInInv = true;
          for (var i = 0; i < list.length; i++) {
            excluded[list[i][0]] = true;
          }
        }
      });
      if (!foundInInv && exGroup.parts && exGroup.parts.length >= 2) {
        var compoundSpec = buildPhraseSpec(exGroup.parts.join(" "));
        if (compoundSpec) {
          fallbackPhrases.push(compoundSpec);
        }
      }
    });

    if (fallbackPhrases.length) {
      for (var docId = 0; docId < index.docs.length; docId++) {
        if (excluded[docId]) {
          continue;
        }
        var doc = index.docs[docId];
        for (var p = 0; p < fallbackPhrases.length; p++) {
          if (phraseMatchesDoc(doc, fallbackPhrases[p].normRegex)) {
            excluded[docId] = true;
            break;
          }
        }
      }
    }
    return excluded;
  }

  function evalBranch(index, branch, excludedDocs) {
    if (branch.kind === "group") {
      var grp = branch.group;
      var weights = resolveGroup(index, grp);
      if (weights) {
        return scoreWeightsMap(index, weights, excludedDocs);
      }
      if (grp.parts && grp.parts.length) {
        // Hyphenated term not in index as a compound: require all its parts.
        var partMaps = [];
        var allTerms = [];
        for (var p = 0; p < grp.parts.length; p++) {
          var pw = resolveGroup(index, { key: grp.parts[p], alts: [grp.parts[p]], weights: [1] });
          if (!pw) {
            return { scores: Object.create(null), terms: [] };
          }
          var scored = scoreWeightsMap(index, pw, excludedDocs);
          partMaps.push(scored.scores);
          allTerms = allTerms.concat(scored.terms);
        }
        var combined = Object.create(null);
        Object.keys(partMaps[0]).forEach(function (docId) {
          var sum = partMaps[0][docId];
          for (var k = 1; k < partMaps.length; k++) {
            if (!partMaps[k][docId]) {
              return;
            }
            sum += partMaps[k][docId];
          }
          combined[docId] = sum;
        });
        return { scores: combined, terms: allTerms };
      }
      return { scores: Object.create(null), terms: [] };
    }

    // branch.kind === "phrase"
    var pSpec = branch.phrase;
    var pGroups = pSpec.groups;
    var phraseScores = Object.create(null);
    if (!pGroups.length) {
      for (var d = 0; d < index.docs.length; d++) {
        if (!excludedDocs[d] && phraseMatchesDoc(index.docs[d], pSpec.normRegex)) {
          phraseScores[d] = pSpec.normRegex.test(index.docs[d].lt) ? 2.0 : 1.0;
        }
      }
      return { scores: phraseScores, terms: [], phrase: pSpec };
    }

    var groupResults = [];
    for (var i = 0; i < pGroups.length; i++) {
      var gw = resolveGroup(index, pGroups[i]);
      if (!gw) {
        return { scores: Object.create(null), terms: [], phrase: pSpec };
      }
      groupResults.push(scoreWeightsMap(index, gw, excludedDocs));
    }

    Object.keys(groupResults[0].scores).forEach(function (docId) {
      var sum = groupResults[0].scores[docId];
      for (var k = 1; k < groupResults.length; k++) {
        if (!groupResults[k].scores[docId]) {
          return;
        }
        sum += groupResults[k].scores[docId];
      }
      var doc = index.docs[docId];
      if (!doc || !phraseMatchesDoc(doc, pSpec.normRegex)) {
        return;
      }
      if (pSpec.words.length > 1) {
        sum *= 1.25;
        if (pSpec.normRegex.test(doc.lt)) {
          sum *= 1.15;
        } else if (pSpec.normRegex.test(doc.lx)) {
          sum *= 1.08;
        }
      }
      phraseScores[docId] = sum;
    });

    return { scores: phraseScores, terms: [], phrase: pSpec };
  }

  // Returns { hits: [{doc, score}], matched: {indexTerm: groupNumber}, partialFallback: boolean }.
  function search(index, query) {
    var parsed = parseBooleanQuery(query);
    var clauses = parsed.clauses;
    var matched = Object.create(null);
    var highlightPhrases = [];

    if (!clauses.length) {
      return { hits: [], matched: matched, partialFallback: false };
    }

    var excludedDocs = buildExcludedDocs(index, parsed);
    var scores = Object.create(null);
    var coverage = Object.create(null);

    clauses.forEach(function (clause, clauseIndex) {
      var clauseDocScores = Object.create(null);
      clause.branches.forEach(function (branch) {
        var res = evalBranch(index, branch, excludedDocs);
        res.terms.forEach(function (term) {
          if (matched[term] === undefined) {
            matched[term] = clauseIndex;
          }
        });
        if (res.phrase) {
          highlightPhrases.push({ spec: res.phrase, group: clauseIndex });
        }
        Object.keys(res.scores).forEach(function (docId) {
          clauseDocScores[docId] = (clauseDocScores[docId] || 0) + res.scores[docId];
        });
      });
      Object.keys(clauseDocScores).forEach(function (docId) {
        scores[docId] = (scores[docId] || 0) + clauseDocScores[docId];
        coverage[docId] = (coverage[docId] || 0) + 1;
      });
    });

    if (highlightPhrases.length) {
      Object.defineProperty(matched, "_phrases", {
        value: highlightPhrases,
        enumerable: false
      });
    }

    var totalClauses = clauses.length;
    var hasOr = clauses.some(function (c) { return c.branches.length > 1; });
    var plainPhrase = !parsed.hasQuotedPhrase && !parsed.explicitAnd && !hasOr
      ? parsed.positiveGroups.map(function (g) { return g.key; }).join(" ")
      : "";

    function finalizeHits(docIds) {
      var list = [];
      docIds.forEach(function (key) {
        var doc = index.docs[key];
        var score = scores[key];
        if (totalClauses > 1) {
          var share = coverage[key] / totalClauses;
          if (share >= 1) {
            score *= 1.25;
            if (plainPhrase && doc.lt.indexOf(plainPhrase) !== -1) {
              score *= 1.15;
            } else if (plainPhrase && doc.lx.indexOf(plainPhrase) !== -1) {
              score *= 1.08;
            }
          } else {
            score *= 0.6 + 0.4 * share;
          }
        }
        score *= typeof doc.b === "number" && doc.b > 0 ? doc.b : 1;
        list.push({ doc: doc, score: score });
      });

      list.sort(function (a, b) {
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

      if (list.length) {
        var cutoff = list[0].score * MIN_RELATIVE_SCORE;
        list = list.filter(function (hit) { return hit.score >= cutoff; });
      }
      return list;
    }

    var strictIds = [];
    var partialIds = [];
    Object.keys(scores).forEach(function (docId) {
      if (coverage[docId] >= totalClauses) {
        strictIds.push(docId);
      } else if (coverage[docId] >= 1) {
        partialIds.push(docId);
      }
    });

    if (strictIds.length) {
      return {
        hits: finalizeHits(strictIds),
        matched: matched,
        partialFallback: false
      };
    }

    if (totalClauses > 1 && !parsed.explicitAnd && !parsed.hasQuotedPhrase && partialIds.length) {
      return {
        hits: finalizeHits(partialIds),
        matched: matched,
        partialFallback: true
      };
    }

    return { hits: [], matched: matched, partialFallback: false };
  }

  // ---------------------------------------------------------------------
  // Excerpts and highlighting (DOM nodes only, never innerHTML)

  function mergeNonOverlappingSpans(rawSpans) {
    if (rawSpans.length <= 1) {
      return rawSpans;
    }
    rawSpans.sort(function (a, b) {
      if (a.start !== b.start) {
        return a.start - b.start;
      }
      return (b.end - b.start) - (a.end - a.start);
    });
    var merged = [];
    for (var i = 0; i < rawSpans.length; i++) {
      var cur = rawSpans[i];
      var last = merged[merged.length - 1];
      if (last && cur.start < last.end) {
        if (cur.end > last.end) {
          last.end = cur.end;
        }
      } else {
        merged.push({ start: cur.start, end: cur.end, group: cur.group });
      }
    }
    return merged;
  }

  function findMatches(text, matched) {
    var spans = [];
    var m;
    if (matched && matched._phrases && matched._phrases.length) {
      for (var p = 0; p < matched._phrases.length; p++) {
        var entry = matched._phrases[p];
        var pRe = new RegExp(entry.spec.displayPattern, "gi");
        while ((m = pRe.exec(text)) !== null) {
          var pStart = m.index + m[1].length;
          var pEnd = pStart + m[2].length;
          spans.push({ start: pStart, end: pEnd, group: entry.group });
        }
      }
    }
    var re = new RegExp(DISPLAY_TOKEN_SOURCE, "g");
    while ((m = re.exec(text)) !== null) {
      var variants = expandRawToken(normalizeText(m[0]));
      for (var i = 0; i < variants.length; i++) {
        if (matched && matched[variants[i]] !== undefined) {
          spans.push({ start: m.index, end: m.index + m[0].length, group: matched[variants[i]] });
          break;
        }
      }
    }
    return mergeNonOverlappingSpans(spans);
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

  // Maps a character offset in doc.x to its 1-based PDF page number via doc.po.
  function pageAtOffset(po, offset) {
    if (!po || !po.length) {
      return null;
    }
    var lo = 0;
    var hi = po.length - 1;
    var page = po[0][1];
    while (lo <= hi) {
      var mid = (lo + hi) >>> 1;
      if (po[mid][0] <= offset) {
        page = po[mid][1];
        lo = mid + 1;
      } else {
        hi = mid - 1;
      }
    }
    return page;
  }

  function pageBoundsAtOffset(po, textLen, offset) {
    if (!po || !po.length) {
      return [0, textLen];
    }
    var lo = 0;
    var hi = po.length - 1;
    var idx = 0;
    while (lo <= hi) {
      var mid = (lo + hi) >>> 1;
      if (po[mid][0] <= offset) {
        idx = mid;
        lo = mid + 1;
      } else {
        hi = mid - 1;
      }
    }
    var start = Math.max(0, po[idx][0]);
    var end = idx + 1 < po.length ? Math.max(start, po[idx + 1][0] - 1) : textLen;
    return [start, Math.min(textLen, end)];
  }

  // Picks up to maxCount short fragments around matches: first one for each
  // query word, then one for each different matching word (so "kn6" shows
  // several different KN6 call signs), then any other matches. The total
  // length never exceeds maxTotal characters.
  function pickFragments(text, spans, size, maxTotal, maxCount, po) {
    var len = text.length;
    if (!spans.length) {
      var firstEnd = po && po.length ? pageBoundsAtOffset(po, len, 0)[1] : len;
      return [snapToWords(text, 0, Math.min(firstEnd, Math.min(maxTotal, size * 2)))];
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
      var bounds = pageBoundsAtOffset(po, len, span.start);
      var boundStart = bounds[0];
      var boundEnd = bounds[1];
      var spanLen = span.end - span.start;
      var start = Math.max(boundStart, span.start - Math.max(0, Math.floor((size - spanLen) / 3)));
      var end = Math.min(boundEnd, Math.max(span.end, start + size));
      start = Math.max(boundStart, Math.min(start, end - size));
      picked.push([start, end]);
    }

    picked.sort(function (a, b) { return a[0] - b[0]; });
    var merged = [];
    picked.forEach(function (f) {
      var last = merged[merged.length - 1];
      var samePage = !po || !po.length || pageAtOffset(po, last ? last[0] : 0) === pageAtOffset(po, f[0]);
      if (last && samePage && f[0] <= last[1] + 3) {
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

  function planExcerpt(doc, matched, size, maxTotal) {
    var hasPo = Boolean(doc.po && doc.po.length);
    var rawText = String(doc.x || "");
    var text = hasPo ? rawText : rawText.replace(/\s+/g, " ").trim();
    if (!text.replace(/\s+/g, "")) {
      return {
        text: "",
        spans: [],
        fragments: [],
        fragmentPages: null,
        pages: hasPo ? [(doc.po[0] && doc.po[0][1]) || 1] : null
      };
    }
    var spans = findMatches(text, matched);
    var fragments = pickFragments(text, spans, size, maxTotal, 3, hasPo ? doc.po : null);
    var fragmentPages = null;
    var pages = null;
    if (hasPo) {
      fragmentPages = [];
      pages = [];
      var fallbackPage = (doc.po[0] && doc.po[0][1]) || 1;
      if (!spans.length) {
        pages.push(fallbackPage);
        fragments.forEach(function () { fragmentPages.push(fallbackPage); });
      } else {
        fragments.forEach(function (range) {
          var fragPage = null;
          for (var i = 0; i < spans.length; i++) {
            if (spans[i].end > range[0] && spans[i].start < range[1]) {
              var p = pageAtOffset(doc.po, Math.max(range[0], spans[i].start));
              if (fragPage === null) {
                fragPage = p;
              }
              if (p && pages.indexOf(p) === -1 && pages.length < 3) {
                pages.push(p);
              }
            }
          }
          if (fragPage === null) {
            fragPage = pageAtOffset(doc.po, range[0]) || fallbackPage;
            if (pages.indexOf(fragPage) === -1 && pages.length < 3) {
              pages.push(fragPage);
            }
          }
          fragmentPages.push(fragPage);
        });
        if (!pages.length) {
          pages.push(fallbackPage);
        }
      }
    }
    return {
      text: text,
      spans: spans,
      fragments: fragments,
      fragmentPages: fragmentPages,
      pages: pages
    };
  }

  // Excerpt made of up to three highlighted fragments joined with " ... ".
  function buildExcerpt(doc, matched, tagName, className, size, maxTotal, plan) {
    var resolved = plan || planExcerpt(doc, matched, size, maxTotal);
    var text = resolved.text;
    if (!text) {
      return null;
    }
    var node = document.createElement(tagName);
    node.className = className;
    var spans = resolved.spans;
    var fragments = resolved.fragments;
    var showPagePills = false;
    if (resolved.fragmentPages && fragments.length >= 2) {
      var firstPage = resolved.fragmentPages[0];
      for (var i = 1; i < resolved.fragmentPages.length; i++) {
        if (resolved.fragmentPages[i] && resolved.fragmentPages[i] !== firstPage) {
          showPagePills = true;
          break;
        }
      }
    }
    fragments.forEach(function (range, position) {
      if (position === 0 && range[0] > 0) {
        node.appendChild(document.createTextNode("\u2026 "));
      } else if (position > 0) {
        node.appendChild(document.createTextNode(" \u2026 "));
      }
      if (showPagePills && resolved.fragmentPages[position]) {
        node.appendChild(element("span", "search-excerpt-page", "p. " + resolved.fragmentPages[position]));
        node.appendChild(document.createTextNode(" "));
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

  function isExternalOrPdfUrl(url) {
    var s = String(url || "");
    return /^https?:\/\//i.test(s) || /\.pdf(?:[?#]|$)/i.test(s);
  }

  function isPdfDoc(doc, rawUrl) {
    return /\.pdf(?:[?#]|$)/i.test(String(rawUrl || "")) || Boolean(doc.du) || doc.s === "newsletters";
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

  // Section badge, date, matched PDF page(s) and presenter for one result.
  function buildMeta(doc, index, matched, tagName, className, pages) {
    var label = index.sectionLabels[doc.s] || "";
    var date = formatDate(doc.d);
    var hasPages = Boolean(pages && pages.length);
    if (!label && !date && !doc.p && !hasPages) {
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
    if (hasPages) {
      var pageLabel = pages.length === 1 ? "Page " + pages[0] : "Pages " + pages.join(", ");
      meta.appendChild(element("span", "search-result-page", pageLabel));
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

  // Builds a lightweight matcher from #hl= and optional &hlt= / &hlp= (no index needed).
  // Only positive terms and positive quoted phrases are matched; -excluded terms,
  // quote characters, and standalone AND/OR operators are never highlighted.
  function buildTargetMatcher(query, hltParam, hlpParam) {
    var exact = Object.create(null);
    var prefixes = [];
    var phrases = [];
    var phraseFallbackExact = Object.create(null);
    var labelParts = [];
    var parsed = parseBooleanQuery(query);

    function addTerm(tok) {
      if (tok.length < 2 || STOPWORDS[tok]) {
        return;
      }
      exact[tok] = true;
      if (prefixes.indexOf(tok) === -1) {
        prefixes.push(tok);
      }
    }

    function addPhrase(spec) {
      if (!spec) {
        return;
      }
      for (var i = 0; i < phrases.length; i++) {
        if (phrases[i].displayPattern === spec.displayPattern) {
          return;
        }
      }
      phrases.push(spec);
      spec.groups.forEach(function (g) {
        g.alts.forEach(function (alt) {
          if (alt.length >= 2 && !STOPWORDS[alt]) {
            phraseFallbackExact[alt] = true;
          }
        });
      });
    }

    parsed.clauses.forEach(function (clause) {
      clause.branches.forEach(function (branch) {
        if (branch.kind === "phrase") {
          addPhrase(branch.phrase);
          labelParts.push(branch.phrase.raw);
        } else if (branch.kind === "group") {
          branch.group.alts.forEach(addTerm);
          labelParts.push(branch.group.key);
        }
      });
    });

    if (hlpParam) {
      String(hlpParam).split("|").forEach(function (rawP) {
        var trimmed = rawP.replace(/\s+/g, " ").trim();
        if (trimmed) {
          addPhrase(buildPhraseSpec(trimmed));
          if (labelParts.indexOf(trimmed) === -1) {
            labelParts.unshift(trimmed);
          }
        }
      });
    }

    if (hltParam) {
      String(hltParam).split(",").forEach(function (raw) {
        var tok = normalizeText(raw).trim();
        addTerm(tok);
      });
    }

    return {
      exact: exact,
      prefixes: prefixes,
      phrases: phrases,
      phraseFallbackExact: phraseFallbackExact,
      hasPhraseFallback: Object.keys(phraseFallbackExact).length > 0,
      hasTerms: prefixes.length > 0 || phrases.length > 0,
      cleanLabel: labelParts.join(" ").replace(/\s+/g, " ").trim()
    };
  }

  function targetMatchesWord(rawWord, matcher, allowPhraseFallback) {
    var variants = expandRawToken(normalizeText(rawWord));
    for (var i = 0; i < variants.length; i++) {
      var v = variants[i];
      if (matcher.exact[v]) {
        return true;
      }
      if (allowPhraseFallback && matcher.phraseFallbackExact && matcher.phraseFallbackExact[v]) {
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
    var parsed = parseBooleanQuery(query);
    if (!parsed.clauses.length) {
      return "";
    }
    var hlTokens = [];
    var hlpList = [];
    parsed.clauses.forEach(function (clause) {
      clause.branches.forEach(function (branch) {
        if (branch.kind === "phrase") {
          if (hlpList.indexOf(branch.phrase.raw) === -1) {
            hlpList.push(branch.phrase.raw);
          }
          if (hlTokens.indexOf(branch.phrase.raw) === -1) {
            hlTokens.push(branch.phrase.raw);
          }
        } else if (branch.kind === "group") {
          if (hlTokens.indexOf(branch.group.key) === -1) {
            hlTokens.push(branch.group.key);
          }
        }
      });
    });

    var cleanHl = hlTokens.join(" ").replace(/\s+/g, " ").trim();
    if (!cleanHl) {
      return "";
    }
    // Build base matcher for the unquoted positive terms only (when hlp is set,
    // phrase-only queries keep hl for display while hlp restricts matching to the phrase).
    var nonPhraseQuery = parsed.positiveGroups.map(function (g) { return g.key; }).join(" ");
    var baseMatcher = buildTargetMatcher(nonPhraseQuery, "", hlpList.join("|"));
    var extra = [];
    if (matched) {
      var terms = Object.keys(matched).sort();
      for (var i = 0; i < terms.length && extra.length < 12; i++) {
        var term = terms[i];
        if (targetMatchesWord(term, baseMatcher, false)) {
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
    if (hlpList.length && !parsed.positiveGroups.length) {
      // Phrase-only query: set hlp for exact phrase matching and hl for clean label
      // (mark phrase-only via hlpOnly=1 so words in hl aren't highlighted separately).
      params.set("hl", cleanHl);
      params.set("hlp", hlpList.join("|"));
      params.set("hlpo", "1");
    } else {
      params.set("hl", nonPhraseQuery || cleanHl);
      if (hlpList.length) {
        params.set("hlp", hlpList.join("|"));
      }
    }
    if (extra.length) {
      params.set("hlt", extra.join(","));
    }
    return "#" + params.toString();
  }

  function resultUrlWithHighlight(doc, siteBase, query, matched) {
    var url = resultUrl(doc, siteBase);
    if (!query || url.indexOf("#") !== -1 || isExternalOrPdfUrl(doc.u) || isExternalOrPdfUrl(url)) {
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
    var pendingInitialPage = parsedPage > 1 ? parsedPage : 0;
    var state = {
      query: "",
      section: initial.get("section") || "all",
      page: parsedPage > 0 ? parsedPage : 1,
      hits: [],
      visible: [],
      matched: null,
      partialFallback: false
    };

    function renderHit(hit) {
      var doc = hit.doc;
      var rawUrl = resultUrl(doc, siteBase);
      var externalOrPdf = isExternalOrPdfUrl(doc.u) || isExternalOrPdfUrl(rawUrl);
      var li = element("li", "search-result");
      var heading = element("h2", "search-result-heading");
      var link = element("a", "search-result-title");
      link.href = resultUrlWithHighlight(doc, siteBase, state.query, state.matched);
      appendHighlightedText(link, doc.t || doc.u || "Untitled page", state.matched);
      if (externalOrPdf) {
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.appendChild(element("span", "sr-only",
          isPdfDoc(doc, rawUrl) ? " (PDF, opens in a new tab)" : " (opens in a new tab)"));
      }
      heading.appendChild(link);
      li.appendChild(heading);

      var excerptPlan = planExcerpt(doc, state.matched, 110, 340);
      var meta = buildMeta(doc, index, state.matched, "p", "search-result-meta", excerptPlan.pages);
      if (doc.du) {
        if (!meta) {
          meta = element("p", "search-result-meta");
        }
        var directLink = element("a", "search-result-direct-pdf", "Direct PDF");
        directLink.href = resultUrl({ u: doc.du }, siteBase);
        directLink.target = "_blank";
        directLink.rel = "noopener noreferrer";
        directLink.setAttribute("aria-label",
          "Direct PDF \u2014 " + (doc.t || "PDF") + " (opens in a new tab)");
        meta.appendChild(directLink);
      }
      if (meta) {
        li.appendChild(meta);
      }
      var excerpt = buildExcerpt(doc, state.matched, "p", "search-result-excerpt", 110, 340, excerptPlan);
      if (excerpt) {
        li.appendChild(excerpt);
      }
      li.appendChild(element("p", "search-result-url", doc.ul || rawUrl));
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
      if (state.section === "newsletters" && index && index.deferredPending && !state.visible.length) {
        setStatus("Loading PAARAgraphs archive\u2026");
        return;
      }
      var total = state.hits.length;
      if (!total) {
        setStatus("No results for " + quoted(q) + ". Try fewer or different words.");
        return;
      }
      var visibleCount = state.visible.length;
      if (state.partialFallback) {
        var partialSuffix = " (no page matched every word)";
        var partialNoun = visibleCount === 1 ? "partial match" : "partial matches";
        if (visibleCount > PAGE_SIZE) {
          var pStart = (state.page - 1) * PAGE_SIZE + 1;
          var pEnd = Math.min(visibleCount, state.page * PAGE_SIZE);
          var pRange = "Showing " + pStart + "\u2013" + pEnd + " of " + visibleCount +
            " partial matches for " + quoted(q);
          if (state.section !== "all") {
            setStatus(pRange + " in " + index.sectionLabels[state.section] + partialSuffix);
          } else {
            setStatus(pRange + partialSuffix);
          }
          return;
        }
        if (state.section !== "all") {
          setStatus(visibleCount + " of " + total + " " +
            (total === 1 ? "partial match" : "partial matches") +
            " for " + quoted(q) + " in " + index.sectionLabels[state.section] + partialSuffix);
        } else {
          setStatus(visibleCount + " " + partialNoun + " for " + quoted(q) + partialSuffix);
        }
        return;
      }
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
        state.partialFallback = false;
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
      if (pendingInitialPage > 0) {
        state.page = pendingInitialPage;
      }
      var result = search(index, q);
      state.hits = result.hits;
      state.matched = result.matched;
      state.partialFallback = !!result.partialFallback;
      if (state.section !== "all" && !index.sectionLabels[state.section]) {
        state.section = "all";
      }
      renderFilters();
      applySection();
      updateStatus();
      if (!index.deferredPending) {
        pendingInitialPage = 0;
      }
      if ((isInitialLoad || !index.deferredPending) && initialPageRaw !== null && !pendingInitialPage) {
        var expectedPage = state.page > 1 ? String(state.page) : null;
        if (expectedPage !== initialPageRaw) {
          initialPageRaw = expectedPage;
          syncUrl();
        }
      }
    }

    input.addEventListener("input", function () {
      updateClearButton();
      window.clearTimeout(debounceTimer);
      debounceTimer = window.setTimeout(function () {
        pendingInitialPage = 0;
        initialPageRaw = null;
        state.page = 1;
        run(false);
        syncUrl();
      }, DEBOUNCE_MS);
    });

    form.addEventListener("submit", function (event) {
      event.preventDefault();
      window.clearTimeout(debounceTimer);
      pendingInitialPage = 0;
      initialPageRaw = null;
      state.page = 1;
      run(false);
      syncUrl();
    });

    if (clearButton) {
      clearButton.addEventListener("click", function () {
        window.clearTimeout(debounceTimer);
        pendingInitialPage = 0;
        initialPageRaw = null;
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
        pendingInitialPage = 0;
        initialPageRaw = null;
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
        pendingInitialPage = 0;
        initialPageRaw = null;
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

    function captureFocusedControl() {
      var el = document.activeElement;
      if (!el || !root.contains(el) || el === input || el === clearButton || el === statusEl) {
        return null;
      }
      if (filters && filters.contains(el) && el.getAttribute("data-section")) {
        return { kind: "filter", section: el.getAttribute("data-section") };
      }
      if (pagination && pagination.contains(el)) {
        if (el.className.indexOf("search-page-prev") !== -1) {
          return { kind: "page-nav", selector: ".search-page-prev" };
        }
        if (el.className.indexOf("search-page-next") !== -1) {
          return { kind: "page-nav", selector: ".search-page-next" };
        }
        if (el.getAttribute("data-page")) {
          return { kind: "page-num", page: el.getAttribute("data-page") };
        }
      }
      if (resultsEl.contains(el) && el.tagName === "A" && el.href) {
        return { kind: "link", href: el.href, className: el.className };
      }
      return null;
    }

    function restoreFocusedControl(saved) {
      if (!saved) {
        return;
      }
      var target = null;
      if (saved.kind === "filter" && filters) {
        target = filters.querySelector("[data-section=\"" + saved.section + "\"]");
      } else if (saved.kind === "page-nav" && pagination) {
        target = pagination.querySelector(saved.selector);
      } else if (saved.kind === "page-num" && pagination) {
        target = pagination.querySelector(".search-page-btn[data-page=\"" + saved.page + "\"]:not(.search-page-prev):not(.search-page-next)");
      } else if (saved.kind === "link") {
        var links = resultsEl.querySelectorAll("a");
        for (var i = 0; i < links.length; i++) {
          if (links[i].href === saved.href && links[i].className === saved.className) {
            target = links[i];
            break;
          }
        }
      }
      if (target && !target.disabled) {
        try {
          target.focus({ preventScroll: true });
        } catch (e) {
          target.focus();
        }
      }
    }

    onIndexUpdate(manifestUrl, function (updated) {
      index = updated;
      if (!state.query) {
        return;
      }
      var savedFocus = captureFocusedControl();
      run(false);
      restoreFocusedControl(savedFocus);
    });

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
    var note = element("p", "site-search-overlay-note");
    note.hidden = true;
    var list = element("div", "site-search-overlay-list");
    list.id = idBase.replace(/-input$/, "") + "-results";
    list.setAttribute("role", "listbox");
    list.setAttribute("aria-label", "Search results");
    var empty = element("p", "site-search-overlay-empty");
    empty.hidden = true;
    var footer = element("div", "site-search-overlay-footer");
    var seeAll = element("a", "site-search-see-all");
    footer.appendChild(seeAll);
    overlay.appendChild(note);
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
      note.textContent = "";
      note.hidden = true;
      list.textContent = "";
      list.hidden = true;
      footer.hidden = true;
      empty.textContent = text;
      empty.hidden = false;
    }

    function renderOption(hit, position, query, matched) {
      var doc = hit.doc;
      var rawUrl = resultUrl(doc, siteBase);
      var externalOrPdf = isExternalOrPdfUrl(doc.u) || isExternalOrPdfUrl(rawUrl);
      var option = element("a", "site-search-option");
      option.id = list.id + "-" + position;
      option.href = resultUrlWithHighlight(doc, siteBase, query, matched);
      if (externalOrPdf) {
        option.target = "_blank";
        option.rel = "noopener noreferrer";
      }
      option.setAttribute("role", "option");
      option.setAttribute("aria-selected", "false");
      option.setAttribute("tabindex", "-1");
      var title = element("span", "site-search-option-title");
      appendHighlightedText(title, doc.t || doc.u || "Untitled page", matched);
      if (externalOrPdf) {
        title.appendChild(element("span", "sr-only",
          isPdfDoc(doc, rawUrl) ? " (PDF, opens in a new tab)" : " (opens in a new tab)"));
      }
      option.appendChild(title);
      var excerptPlan = planExcerpt(doc, matched, 85, 260);
      var meta = buildMeta(doc, index, matched, "span", "site-search-option-meta", excerptPlan.pages);
      if (meta) {
        option.appendChild(meta);
      }
      var excerpt = buildExcerpt(doc, matched, "span", "site-search-option-excerpt", 85, 260, excerptPlan);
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
      if (result.partialFallback) {
        note.textContent = "Partial matches \u2014 no page matched every word";
        note.hidden = false;
      } else {
        note.textContent = "";
        note.hidden = true;
      }
      list.hidden = false;
      empty.hidden = true;
      footer.hidden = false;
      seeAll.textContent = "";
      seeAll.appendChild(document.createTextNode(
        "See all " + hits.length + (result.partialFallback
          ? (hits.length === 1 ? " partial match " : " partial matches ")
          : (hits.length === 1 ? " result " : " results "))));
      var arrow = element("span", "", "\u2192");
      arrow.setAttribute("aria-hidden", "true");
      seeAll.appendChild(arrow);
      seeAll.href = seeAllUrl(q);
      var partialPrefix = result.partialFallback ? "Partial matches; no page matched every word. " : "";
      setStatus(partialPrefix + (hits.length === 1
        ? "1 result. Use the down arrow key to select it."
        : "Showing " + shown.length + " of " + hits.length +
          " results. Use the up and down arrow keys to choose one."));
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

    onIndexUpdate(manifestUrl, function (updated) {
      index = updated;
      if (overlay.hidden || !hasFocus() || !longEnough(currentQuery())) {
        return;
      }
      var activeHref = active >= 0 && options[active] ? options[active].href : null;
      update();
      if (activeHref) {
        for (var i = 0; i < options.length; i++) {
          if (options[i].href === activeHref) {
            setActive(i);
            break;
          }
        }
      }
    });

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
          var chosen = options[active];
          if (chosen.target === "_blank") {
            chosen.click();
            close();
          } else {
            window.location.assign(chosen.href);
          }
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

  function findTargetSpans(text, matcher, allowPhraseFallback) {
    var spans = [];
    var m;
    if (matcher.phrases && matcher.phrases.length) {
      for (var p = 0; p < matcher.phrases.length; p++) {
        var pRe = new RegExp(matcher.phrases[p].displayPattern, "gi");
        while ((m = pRe.exec(text)) !== null) {
          var pStart = m.index + m[1].length;
          spans.push({ start: pStart, end: pStart + m[2].length });
        }
      }
    }
    if (matcher.prefixes.length || allowPhraseFallback) {
      var re = new RegExp(DISPLAY_TOKEN_SOURCE, "g");
      while ((m = re.exec(text)) !== null) {
        if (targetMatchesWord(m[0], matcher, allowPhraseFallback)) {
          spans.push({ start: m.index, end: m.index + m[0].length });
        }
      }
    }
    return mergeNonOverlappingSpans(spans);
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
      var hlpParam = (params.get("hlp") || "").trim();
      var phraseOnly = params.get("hlpo") === "1" && Boolean(hlpParam);
      if (!query && !hlpParam) {
        return;
      }
      var matcher = buildTargetMatcher(phraseOnly ? "" : query, params.get("hlt") || "", hlpParam);
      if (!matcher.hasTerms) {
        return;
      }
      var bannerQuery = matcher.cleanLabel || query || hlpParam.replace(/\|/g, " ");

      var showText = (window.NodeFilter && window.NodeFilter.SHOW_TEXT) || 4;
      var walker = document.createTreeWalker(main, showText);
      var textNodes = [];
      var current;
      while ((current = walker.nextNode())) {
        if (!isIgnoredForHighlight(current, main)) {
          textNodes.push(current);
        }
      }

      function collectMarks(useFallback) {
        var foundMarks = [];
        for (var i = 0; i < textNodes.length; i++) {
          var node = textNodes[i];
          var text = node.nodeValue || node.data || "";
          if (!text) {
            continue;
          }
          var spans = findTargetSpans(text, matcher, useFallback);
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
            foundMarks.push(mark);
            pos = span.end;
          }
          if (pos < text.length) {
            fragment.appendChild(document.createTextNode(text.slice(pos)));
          }
          parent.insertBefore(fragment, node);
          parent.removeChild(node);
        }
        return foundMarks;
      }

      var marks = collectMarks(false);
      if (!marks.length && matcher.hasPhraseFallback) {
        marks = collectMarks(true);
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
        summary.textContent = total + " " + noun + " for " + quoted(bannerQuery) +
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
