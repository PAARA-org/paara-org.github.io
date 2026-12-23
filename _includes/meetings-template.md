<div class="meetings-archive" data-search-ignore="true" markdown="1">

<div class="meetings-callout">
  <div class="meetings-callout-info">
    <div class="meetings-callout-title">Club &amp; Board Meetings</div>
    <div class="meetings-callout-meta">1st Friday at 7:00 PM &middot; Cubberley Community Center Room H6 &amp; Zoom</div>
  </div>
  <a class="meetings-callout-link" href="/meeting-info.html">Directions, Zoom tips &amp; Board meetings <span aria-hidden="true">&rarr;</span></a>
</div>

## Past Meetings

{% assign years = site.data.meetings.years %}{% if years and years.size > 0 %}
<div class="meetings-toolbar">
  <a class="meetings-youtube-link" href="https://youtube.com/@paarapresentations-c3w?si=0nIFJeYS5yRwfU9A" target="_blank" rel="noopener noreferrer">YouTube channel <span class="sr-only">(opens in a new tab)</span><span aria-hidden="true">&nearr;</span></a>
  <button type="button" class="meetings-toggle-all" id="meetings-toggle-all" hidden>Expand all years</button>
</div>

<div class="meetings-years-list">
{%- for entry in years -%}
{%- assign count = entry.meetings.size -%}
{%- assign videos = entry.video_count | default: 0 %}
<details class="meetings-year" id="meetings-year-{{ entry.year }}"{% if forloop.first %} open{% endif %}>
  <summary class="meetings-year-summary">
    <span class="meetings-year-heading">{{ entry.year }}</span>
    <span class="meetings-year-meta">{{ count }} {% if count == 1 %}meeting{% else %}meetings{% endif %}{% if videos > 0 %} &middot; {{ videos }} with video{% endif %}</span>
    <svg class="meetings-year-chevron" viewBox="0 0 20 20" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 7.5 10 12.5 15 7.5"/></svg>
  </summary>
  <div class="meetings-year-body">
  <ul class="meetings-list">
  {%- for m in entry.meetings %}
  <li class="meetings-item"><span class="meetings-month">{{ m.month | escape }}</span><div class="meetings-item-main"><a class="meetings-topic" href="{{ m.url | escape }}">{{ m.topic | escape }}</a>{% if m.presenter and m.presenter != "" %}<span class="meetings-presenter">{{ m.presenter | escape }}</span>{% endif %}</div>{% if m.has_video %}<span class="meetings-video-badge">Video</span>{% endif %}</li>
  {%- endfor %}
  </ul>
  </div>
</details>
{%- endfor %}
</div>

<script>
(function () {
  var btn = document.getElementById("meetings-toggle-all");
  var years = Array.prototype.slice.call(document.querySelectorAll(".meetings-year"));
  if (!btn || !years[1]) return;
  btn.hidden = false;
  function sync() {
    var allOpen = years.every(function (y) { return y.open; });
    btn.textContent = allOpen ? "Collapse older years" : "Expand all years";
  }
  btn.addEventListener("click", function () {
    var allOpen = years.every(function (y) { return y.open; });
    years.forEach(function (y, i) { y.open = allOpen ? i === 0 : true; });
    sync();
  });
  years.forEach(function (y) { y.addEventListener("toggle", sync); });
  sync();
})();
</script>
{% endif %}

</div>
