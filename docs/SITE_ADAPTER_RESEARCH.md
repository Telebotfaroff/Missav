# Site Adapter Research

Last audited: 2026-12-10  
Source: GitHub Actions workflow `Site HTML Structure Audit`, run #3.  
Audit scope: 33 URLs configured in `sites.json`; HTML was fetched without browser automation.

## Architecture decision

Every website must have its own adapter and parsing rules. Do not create one universal scraper or one universal player parser. Shared code is limited to transport/session management, retries, rate limiting, download streaming, file validation, progress events, and the bot-facing result types.

The notes below describe what was actually observed in the saved HTML. "Unknown" means the current artifact does not establish the behavior; it must not be guessed in implementation.

## Audit outcome

- 33 configured targets.
- 32 HTTP 200 responses.
- 1 HTTP 404: PornVov search test.
- ThePornBang search test returned HTTP 200 but redirected to its homepage, so it did not prove search works.
- All other tested home, listing, profile, category, search, or video-detail targets returned useful HTML.
- This is a static HTML audit. No browser automation, login, or live media download was performed.

## 1. PornGrey

### URL patterns observed

- Home: `/`
- Video listing: `/videos_{section-id}/`, with pagination such as `/videos_13/2/`
- Search: `/search?q={query}`
- Search pagination: `/search/?q={query}&sort=watch&page={page}`
- Pornstar index: `/pornstars_{section-id}/`
- Pornstar profile: `/pornstar/{slug}_p{id}/`
- Studio index: `/studios_{section-id}/`
- Category: `/category/{slug}_c{id}/`
- Video detail: `/video/{slug}_v{version}/`

### HTML and parsing clues

- Search form: GET, action `/search`, input name `q`, id `searchs`.
- Video cards: `.cards__item`; title text is in `.cards__title`.
- Model cards: `.card-model`.
- Pagination: `.pagination` / `.pagination-holder`.
- Category/profile pages use the same video-card family, but the card contents vary by page type.
- Studio index uses a card grid; confirm the exact studio-card selector against additional pages before coding it.

### Video/player extraction

The video-detail page contains a JavaScript `flashvars` object. The sample exposes:
- `video_id`, `video_title`, `video_categories`
- `video_url` (360p)
- `video_alt_url` (480p)
- `video_alt_url2` (720p)
- `video_alt_url3` (1080p)
- Corresponding `*_text` quality labels and HD flags
- `postfix` and `preview_url`

The sample stream URLs use the site's own `/get_stream/{video-id}-{height}.mp4` route with `md5` and `timestamp` query values. Preserve the complete URL as found. Do not synthesize a signature or timestamp from the video ID.

### Adapter implementation notes

Implement a PornGrey-specific search parser, section/category/profile pagination parser, and flashvars parser. Test missing quality keys and pages where a quality is not available.

## 2. Porneec

### URL patterns observed

- Home/listing: `/`
- Search: `/?s={query}` (WordPress search)
- Actors index: `/actors/`
- Actor index pagination: `/actors/page/{page}/`
- Actor profile: canonical route `/actor/{slug}/`
- Actor links on the index may initially appear as `/?actors={slug}`; the tested URL redirected to the canonical `/actor/{slug}/`.
- Channel/studio-like pages: `/c/{slug}/`
- Category: WordPress category route `/category/{slug}/`
- Video detail: root-level WordPress post slug, e.g. `/{post-slug}/`

### HTML and parsing clues

- WordPress-style search form: GET to `/`, input name/id `s`.
- Video cards: `.thumb-block.video-preview-item`; WordPress post IDs and taxonomy/actor names are encoded in element classes (for example `post-{id}`, `category-{slug}`, `actors-{slug}`).
- Actor cards: `.thumb-block` with `.actor-title`.
- Pagination: `.pagination`.
- Search results use the same WordPress video-card family.
- The site exposes a WordPress REST API link and post JSON alternate link in the tested video HTML.

### Video/player extraction

The tested video page is a WordPress post using the Clean Tube Player plugin:
- A meta element with `itemprop="contentUrl"` contains the direct MP4 URL.
- The player iframe uses `data-litespeed-src`; its `q` parameter is Base64-encoded player markup.
- Decoding that parameter yields a video element with a `source` element and an MP4 URL.
- The iframe's normal `src` was `about:blank` in the saved static HTML because it is lazy-loaded.

The sample's media host is an external Bunny CDN host. Do not assume every post uses the same host, filename, or source count.

### Adapter implementation notes

Use a Porneec-specific WordPress parser. Prefer the explicit `itemprop=contentUrl` value when present; use the lazy iframe payload as a page-specific fallback. Parse WordPress post ID, title, categories, tags, actors, duration, thumbnail, and canonical URL independently of the other sites.

### Search status

The `?s=` search test returned a real search-results page with video cards. This route is confirmed.

## 3. PornVov

### URL patterns observed

- Home: `/`
- Search form: GET `/search/`, input name `q`
- Search test URL `/search/?q=Keisha+Grey` returned HTTP 404; search is not confirmed yet.
- Video listing: `/videos/`, pagination `/videos/{page}/`
- Category: `/category/{slug}/`, pagination `/category/{slug}/{page}/`
- Pornstar index: `/pornstars/`
- Pornstar profile: `/pornstar/{slug}/`
- Studio index: `/studios/`
- Studio profile: `/studio/{slug}/`, pagination `/studio/{slug}/{page}/`
- Video detail: `/video/{slug}/`

### HTML and parsing clues

- Video cards: `.list-videos .item`.
- Pornstar profile listing uses `.list-videos.models .item`.
- Studio profile listing uses `.list-videos.dvds .item`.
- Pagination: `.pagination` / `.pagination-holder`.
- Preview clips appear in `data-preview` attributes and must not be mistaken for full video sources.

### Video/player extraction

The video-detail page contains a `flashvars` object with:
- `video_id`, `video_title`, `video_categories`
- `video_url` (360p)
- `video_alt_url` (480p)
- `video_alt_url2` (720p)
- `video_alt_url3` (1080p)
- Quality text labels and HD flags

The sample URLs use `/get_stream/{video-id}-{height}.mp4` with `md5` and `timestamp` query values. Preserve the full extracted URL. This player structure resembles the one seen on PornGrey, but it still belongs in a separate PornVov adapter.

### Adapter implementation notes

Implement PornVov's own route resolver and listing parser. The search endpoint needs another test using browser/form behavior before implementation; do not treat the 404 as an empty result set.

## 4. ThePornBang

### URL patterns observed

- The audited homepage path: `/home53/`
- Search form: GET to `/`, input name `q`
- Search test `/?q=Keisha+Grey` returned HTTP 200 but redirected to `/home53/`; no search results were demonstrated.
- Video listing: `/videos_{section-id}/`
- Top rated: `/top-rated_{section-id}/`
- Category: `/category/{slug}_c{id}/`
- Pornstar profile: `/pornstar/{slug}_p{id}/`
- Studio profile: `/studio/{slug}_s{id}/`
- Video detail: `/video/{slug}_v{version}/`
- Entity pagination was observed as a trailing path segment, e.g. `/pornstar/{slug}_p{id}/2/` and `/studio/{slug}_s{id}/2/`.

### HTML and parsing clues

- Video cards are inside `.videosList`; individual cards use `.item`.
- Category, pornstar, and studio pages share the general `.videosList .item` family.
- The page contains many additional `.item` elements for navigation and side content, so scope selectors to `.videosList` rather than selecting every `.item`.
- Preview clips are exposed via `data-preview` and are not full video sources.

### Video/player extraction

The video page contains a `flashvars` object with:
- `video_id`, `video_title`, `video_categories`
- `video_url` (480)
- `video_alt_url` (720)
- `video_alt_url2` (1080)
- `video_alt_url3` (2160 / 4K)
- Quality text labels and HD/4K flags

The sample uses `/get_stream/{video-id}-{height}.mp4` URLs with `md5` and `timestamp` query values. The player resembles PornVov's, but quality naming, route parsing, and page layout remain site-specific.

### Adapter implementation notes

Use a ThePornBang-specific parser and scope card extraction to `.videosList`. Search needs a browser/form submission test; the static GET probe did not establish a working search-results URL.

## 5. Neporn

### URL patterns observed

- Home: `/`
- Search: `/search/?q={query}`; search results may also link to normalized `/search/{query}/` paths.
- Latest listing: `/latest-updates/{page}/`
- Models index: `/models/`, pagination `/models/{page}/`
- Model profile: `/models/{slug}/`
- Categories index: `/categories/`
- Category: `/categories/{slug}/`
- Video detail: `/video/{numeric-id}/{slug}/`

### HTML and parsing clues

- Search form: GET `/search/`, input name `q`, with a `data-url` search template.
- Video cards: `.list-videos .item`.
- Listing cards include thumbnail image attributes such as `src`, `data-webp`, `data-cnt`, and `data-preview`.
- `data-preview` is a preview clip route, not a full download URL.
- Pagination is rendered in `.pagination.np-pager`; some page links use anchors such as `#search` or `#videos`, indicating client-side pagination behavior.

### Video/download extraction

The tested detail page contains a dedicated download list:
- Download anchor is inside `li.sort.download`.
- The anchor's `href` is the full download URL and includes `download=true` plus `download_filename`.
- The URL uses the site's `/get_file/{bucket}/{file-token}/{range}/{video-id}/{filename}/` route and a `v-acctoken` query token.
- Player JavaScript `flashvars.video_url` contains a tokenized MP4 URL.
- Schema.org `VideoObject.contentUrl` also contains the base MP4 URL.
- The sample page exposed a 720p download option; do not assume every video has only one quality.

### Adapter implementation notes

Use a Neporn-specific parser. Extract actual download anchors first, then use the page's player configuration and Schema.org metadata as fallbacks. Preserve the full URL and query string byte-for-byte. Never turn `data-preview` into a download candidate.

## Shared internal result contract (not shared scraping logic)

Each adapter should translate its own parsed values into a common bot-facing structure, for example:

- `site`
- `source_url`
- `video_id` (nullable)
- `title`
- `duration` (nullable)
- `thumbnail_url` (nullable)
- `models` (list)
- `categories` (list)
- `qualities` (list of label + exact URL)
- `download_url` (nullable)
- `metadata` (site-specific extras)

The shared contract is only a normalized output. It must not dictate how each adapter searches, parses HTML, resolves player data, or paginates.

## Remaining research before adapter coding

1. Re-test PornVov search using a browser-driven form submission; its direct static query returned 404.
2. Re-test ThePornBang search using browser-driven form submission; the static query redirected to the homepage.
3. Test at least two video pages per site to verify quality fields can be absent or differently named.
4. Test Neporn videos with more than one download quality and confirm whether the download list is always present.
5. Confirm pagination behavior on Neporn search/category/model pages and any JS-driven paging.
6. Only after these checks, implement the five independent adapters. No adapter implementation has been started by this research commit.
