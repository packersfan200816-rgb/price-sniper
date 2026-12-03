# Price-Error & Hidden Clearance Sniper

A lightweight, zero-cost, zero-dependency Python deal monitor that runs automatically on GitHub Actions every 15 minutes and sends instant push notifications to your phone via [ntfy.sh](https://ntfy.sh).

## Features

- **Low-Block Public RSS & Atom Feeds:** Pre-configured with Slickdeals (Frontpage, Popular Deals, Hot Deals, Freebies), DealNews, and Ben's Bargains, plus ready-to-toggle templates for Reddit (`r/deals`, `r/buildapcsales`, `r/Freebies`) using a custom `User-Agent` header.
  > **Note on Reddit RSS:** Reddit shut down public unauthenticated `.rss` endpoints on November 13, 2026 (returning HTTP 404/429). The three Reddit feeds are included in `config.json` with `"enabled": false`—to monitor them, swap in a Reddit RSS bridge or Google Alerts RSS URL (`site:reddit.com/r/buildapcsales`) and set `"enabled": true`.
- **Strict Brand-New Filter:** Automatically drops used, refurbished, refurb, renewed, open-box, pre-owned, scratch-and-dent, reconditioned, and b-stock listings (while avoiding false exclusions on words like `unused` or `can be used with`).
- **High-Value Deal Triggers:**
  - **Urgent Priority (`urgent` / 5):** Price errors, glitches, hidden clearance, penny deals, freebies (`free`, `$0.00`, `100% off`), and `YMMV` (smartly ignoring `"Free Shipping"` and `"BPA-Free"` noise).
  - **Deep Discounts (`default` / 3):** Regex parser detects discounts of **70% off or higher** (e.g., `75% off`, `Save 80%`, `50-85% off`) while ignoring non-discount percentages like `75% mechanical keyboard` or `100% cotton`.
  - **Custom Watchlist (`default` / 3):** Configurable brand/item keywords (e.g., `DeWalt`, `Milwaukee`, `3D printer`, `filament`, `LEGO`).
- **Rolling Deduplication:** Stores the last 500 alerted deal URLs/IDs in `seen_deals.json` so you never get alerted twice.
- **Zero External Dependencies:** Uses only the Python 3 standard library for fast, reliable GitHub Actions runs.

---

## Project Structure

```text
price-sniper/
├── .github/
│   └── workflows/
│       └── sniper.yml      # Runs every 15 minutes & commits seen_deals.json when updated
├── tests/
│   └── test_sniper.py      # Unit tests for filtering, regex parsing, deduplication, and ntfy
├── config.json             # Customizable RSS feeds, keywords, exclusions, and thresholds
├── seen_deals.json         # Rolling list of the last 500 alerted deal IDs
├── sniper.py               # Main script (pure Python stdlib)
└── README.md
```

---

## Step-by-Step Setup (100% Free)

### 1. Subscribe to a Private Topic on `ntfy.sh`

1. Install the free **ntfy** app on your phone:
   - [Android (Google Play / F-Droid)](https://ntfy.sh/)
   - [iOS (App Store)](https://apps.apple.com/us/app/ntfy/id1625396347)
2. Open the app, tap **`+`** (Subscribe to topic), and invent a **hard-to-guess topic name** (since public `ntfy.sh` topics act like passwords), for example:
   ```text
   sniper-deals-k9x4m2p7q8
   ```
3. Tap **Subscribe**. Keep this exact topic string handy for Step 3.
4. *(Optional)* In the ntfy app settings for that topic, enable **Instant Delivery** / high-priority notifications so `urgent (5)` price errors wake your phone immediately.

### 2. Upload This Folder to a GitHub Repository

1. Create a new repository on [GitHub](https://github.com/new) (e.g., `price-sniper`).
   > **Free Tier Tip:** Public repositories receive **unlimited free GitHub Actions minutes**, and your `NTFY_TOPIC` stays completely hidden inside GitHub Secrets. Private repositories have a 2,000 free minutes/month limit; because GitHub rounds each run up to 1 minute, running every 15 minutes uses ~2,880 billed minutes/month on a private repo (if you prefer a private repo, change the cron in `.github/workflows/sniper.yml` to `*/30 * * * *`).
2. Push this folder to your new repository:
   ```bash
   cd price-sniper
   git init
   git add .
   git commit -m "Initial Price-Error & Hidden Clearance Sniper"
   git branch -M main
   git remote add origin https://github.com/<your-username>/price-sniper.git
   git push -u origin main
   ```

### 3. Add Your `NTFY_TOPIC` GitHub Secret

1. Open your GitHub repository in a browser.
2. Go to **Settings** → **Secrets and variables** → **Actions**.
3. Click **New repository secret**.
4. Set:
   - **Name:** `NTFY_TOPIC`
   - **Secret:** your secret topic from Step 1 (e.g. `sniper-deals-k9x4m2p7q8`)
5. Click **Add secret**.

### 4. Test & Verify the Workflow

1. Open the **Actions** tab in your GitHub repository.
2. Click **Price-Error & Hidden Clearance Sniper** in the left sidebar.
3. Click **Run workflow** (check **dry_run** first if you only want to inspect logs, or leave it unchecked to send real alerts to your phone).
4. Once enabled, GitHub Actions will automatically run the sniper every 15 minutes and commit updates to `seen_deals.json` whenever new deals are alerted.

---

## Customizing `config.json`

Edit `config.json` directly—no Python changes required:

- **`feeds`**: Add any public RSS 2.0 or Atom feed URL, or set `"enabled": false` to pause a source.
- **`excluded_terms`**: Add or remove condition words to drop (case-insensitive, word-boundary aware).
- **`urgent_keywords`**: Terms that trigger an **urgent (priority 5)** alert.
- **`watchlist_keywords`**: Brands, tools, or items that always alert when brand-new.
- **`min_discount_percent`**: Minimum percentage drop required to trigger a clearance alert (default: `70`).
- **`max_seen_deals`**: Rolling deduplication history size (default: `500`).

---

## Local Usage & Testing

Preview matching deals in your terminal without sending notifications or modifying `seen_deals.json`:

```bash
python sniper.py --dry-run
```

Add `--verbose` to see per-feed parsed item counts and excluded listings:

```bash
python sniper.py --dry-run --verbose
```

Run a live pass locally (sends notifications and updates `seen_deals.json`):

```bash
# PowerShell
$env:NTFY_TOPIC="your-secret-topic"
python sniper.py

# macOS / Linux
NTFY_TOPIC="your-secret-topic" python3 sniper.py
```

Run the unit test suite:

```bash
python -m unittest discover -s tests -v
```
