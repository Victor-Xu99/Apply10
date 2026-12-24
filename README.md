# Apply10

A local job tracker that ranks entry-level and internship postings against your resume and criteria, shows the Top 10 you haven't applied to, and keeps a permanent record of what you've applied to. It runs on localhost with no cloud services or login.

## Setup

You need Python 3.11 or newer.

```bash
python -m venv .venv
```

```bash
.venv\Scripts\activate
```

```bash
pip install -r requirements.txt
```

```bash
python run.py --demo
```

Then open http://127.0.0.1:8000. Demo mode shows 16 fake jobs from a separate `demo.db`, so they never mix with real data. Its Refresh button is turned off.

When you're ready for real jobs:

```bash
python run.py
```

Click **Refresh jobs**. The first fetch takes a few minutes, and later ones are faster because full postings are saved.

## Desktop shortcut (Windows)

To put an Apply10 shortcut on your desktop:

```bash
powershell -ExecutionPolicy Bypass -File scripts\create-shortcut.ps1
```

Double-click it to start the app and open it in your browser. The app runs in a minimized window on the taskbar, and closing that window stops it. Double-clicking again while it's running just opens the browser. Run the script again if you move the project folder.

## Commands

| Command | What it does |
|---|---|
| `python run.py` | Start the app |
| `python run.py --demo` | Start the app on fake jobs |
| `python run.py --refresh` | Fetch, dedupe and rescore from the command line |
| `python run.py --refresh --force` | Same, but recheck every source instead of using the 1-hour cache |
| `python run.py --rescore` | Reapply filters and scores to stored jobs after editing config |
| `python run.py --parse-resume --force` | Regenerate `profile.yaml` from the resume, **overwriting your edits** |
| `python run.py --check-sources` | Count jobs on every board, to test edits to `companies.yaml` |
| `python run.py --open` | Start the app and open the browser, or just open it if it's already running |
| `python run.py --port 9000` | Use another port |
| `python -m pytest` | Run the tests |

## Files you can edit

Run `python run.py --rescore` after editing any of these, except `companies.yaml`, which needs a refresh.

### profile.yaml
Generated from `resume/Victor-Xu-Resume.pdf` the first time the app runs. Your edits are kept unless you pass `--parse-resume --force`.

- `skills` are matched against postings for Experience fit.
- `keywords` add a small bonus when a posting mentions them.
- `graduation_date` drops new-grad roles aimed at earlier classes.

### config.yaml
- `weights`: how much each criterion counts. They're normalized, so they don't need to total 100. The Weights page can set them for you.
- `auto_refresh`: how often to refresh while the app runs, and whether to notify you about new High jobs.
- `follow_up`: the days before **Follow up?** and **Probably ghosted** appear.
- `cover_letter`: the Ollama model that writes cover letters.
- `badges`: the score cutoffs for High and Medium.
- `top10`: whether to group a role's cities into one row, and the most rows one company can take.
- `priority_companies`: companies whose jobs fill the top of the list first, marked with the `label` badge. It's set to Meta, Apple, Amazon, Netflix, Google, Microsoft and NVIDIA (FAANG+), with other names they post under. Set `rank_first: false` to rank everyone by score alone.
- `posting_age`: how many points older postings lose, and from what age.
- `salary_bands`: annual pay mapped to a score.
- `location`: your home, tier scores and cities. A job within `hub_radius_miles` of a listed city counts as that city.
- `filters.max_years_experience`: the hard limit on required years.
- `filters.accepted_terms`: the internship terms you can work, such as `Summer 2027`.
- `filters.role_families` and `exclude_title_terms`: which titles count as target roles.
- `filters.us_only`: drop jobs where every location is outside the US.
- `experience_fit`: how much explicit entry-level titles gain, and how much generic titles asking for years of experience lose.

Distances use `data/cities.yaml`. A US city that isn't listed there scores `other_us_score`, so add any that matter to you.

### companies.yaml
The boards to pull from, grouped by platform. The `slug` is the name in the company's board URL, such as `stripe` in `boards.greenhouse.io/stripe`. Run `--check-sources` after editing. A slug can belong to a different company with a similar name, so look at the jobs it returns.

Workday sites go under `workday` with the URL of the company's job search page, such as `https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite`. Since big companies list thousands of jobs, Apply10 searches each site for `fetch.workday_search_terms` and fetches full postings only for titles that could pass the filters. **Many Workday sites turn away automated requests with a security check.** Apply10 doesn't try to get past it. That board shows as failed in the refresh notes and its jobs stay as they were, so run `--check-sources` to see which sites work. The list is empty by default.

### company_ratings.csv
Your own ratings, from Glassdoor, Blind or anywhere else. Blank cells are ignored.

```csv
company,wlb_score,reputation_score
Stripe,7,9
```

Rows can use commas or tabs, so pasting from a spreadsheet works. Scores run from 1 to 10. Use the company name as it appears in the app, since "Epic Systems" won't match a posting that says "Epic". A rating overrides the work-life balance wording signals and the built-in reputation list for that company.

### .env
Optional API keys. Copy `.env.example` to `.env` and fill in the keys you have. A source without a key is skipped.

## Pages

| Page | What it's for |
|---|---|
| **Top 10** | The best jobs you haven't handled. Jobs first seen since your last visit get a **New** badge. A visit counts as new after 30 minutes away. |
| **All jobs** | Every eligible job, with search, filters for priority, work mode and location, and sorting by score, newest, pay or company. Your filters are remembered until you change them or click **Clear**. **What did the filters drop?** links to the Filtered out page. |
| **Applied** | Stage, interview time, notes and follow-up nudges for each application. |
| **Insights** | How far your applications get, applications per week, which groups reply most, and the skills your eligible jobs ask for that aren't on your resume. |
| **Companies** | Notes and contacts per company, such as referrals and recruiters. Click any company name to open its page. A **Notes** badge marks companies you've written about. |
| **Answers** | Your details and answers for filling in applications. |
| **Weights** | Sliders that preview the Top 10 under other weights. **Save and rescore** writes them to `config.yaml`. It's off in demo mode. |
| **Filtered out** | Why listings were dropped, with counts and examples from the last refresh, so you can spot a filter that's too strict. |

Clicking a job opens "Why this score?". It also lists the skills the posting names, with the ones on your resume checked.

## Tracking applications

In the Applied tab, set each application's stage: Applied, Assessment, Interview, Offer, Rejected or Withdrawn. Each change is recorded with its date, and **History** shows them. The line at the top counts them. Rechecking a job you unchecked starts it over at Applied, and its earlier history is kept.

**Manual Add** records an application to a job Apply10 didn't find. Only the title and company are required. You can also save the link, location, pay, stage, how you found it, an application ID, a status page link, a contact, notes and the job description. If Apply10 already has the job, it marks that one as applied instead. If a later refresh finds a job you added, the board's details take over and your stage, dates and notes stay. **Edit** changes or deletes an application you added.

- **Follow-ups:** an application that's still Applied, Assessment or Interview gets **Follow up?** after 14 days without a change, and **Probably ghosted** when it's still at Applied after 30. **I followed up** resets the clock. Set the days under `follow_up` in `config.yaml`. The Top 10 shows how many need one.
- **Interviews:** enter an interview or assessment time to list it under **Coming up**. Download one event or all of them as an `.ics` file for any calendar app. Each event has a reminder an hour before.
- **Score when applied:** each application keeps the score it had when you checked it, so Insights can tell whether High-scored jobs reply more often.
- **CSV export** includes the stage, interview time, last follow-up, score when applied and the full stage history.

## Cover letters

**Cover letter**, next to a job's Apply link, drafts a letter from your resume PDF and the job description. It runs on your PC through [Ollama](https://ollama.com), so your resume isn't sent anywhere.

1. Install Ollama and leave it running.
2. Download the model, which is about 6 GB:

   ```bash
   ollama pull gemma4:e4b-it-qat
   ```

- **Other models:** set `cover_letter.model` in `config.yaml`. Ollama's cloud models are refused, since they would send your resume off this PC.
- **Missing descriptions:** when a posting's text isn't saved, paste it in. It's kept with the letter and doesn't change the job's score.
- **Changes:** edit the letter directly, or write it again with an instruction such as "shorter". **Switch to previous draft** brings back the version before.
- **Contact details:** your name, phone, email and links come from the top of the resume. The app adds them, not the model.
- **Check before sending** lists skills and numbers in the letter that aren't on your resume. It can't catch every false claim, so read the whole letter.

## Filling applications

**Fill application** opens a job's form in your browser and fills it in. You check it and submit it yourself. It works on Greenhouse, Ashby and Lever, and the button only shows on jobs it supports. To list just those, check **Autofill only** on the **All jobs** page.

1. Open the **Answers** page, check what came from your resume, answer the eligibility questions and save.
2. In Chrome or Edge, open `chrome://extensions` or `edge://extensions` and turn on **Developer mode**.
3. Click **Load unpacked** and choose this project's `extension` folder. After the extension's files change, click its reload button there.

It also works in Zen. The **Answers** page has those steps, for a temporary or a lasting install. After the extension's files change, load or install it again.

- **It never submits** and never ticks a checkbox, since those are often agreements.
- **Left for you:** the panel on the form lists required questions it didn't answer and outlines them in red. Work authorization and sponsorship are answered only when your saved answers fit the wording exactly. Gender, race, disability and veteran questions are always left, unless you add them under **Your own answers**.
- **Drafts:** open questions such as "Why us?" are drafted by the local model and outlined in amber. Edit them before you submit.
- **Files:** it attaches your resume, plus the cover letter if you've written one for that job. Some sites upload files as soon as they're attached, and Ashby saves what's entered as you go, before you submit.
- **Known gap:** Greenhouse's city search box is left for you.
- **Privacy:** the extension runs only on those three sites and Apply10's own pages. Each click makes a token that lasts an hour, and Apply10 gives out your details only to a request with that token.

## Automatic refresh

While the app is running it refreshes every `auto_refresh.every_hours` (6 by default), counted from the last refresh, and shows the next time next to **Refresh jobs**. Set it to `0` to turn it off. When a scheduled refresh finds new eligible jobs with a High score, Windows shows a notification, and clicking it opens the app. Turn that off with `auto_refresh.notify: false`. Nothing runs while the app is closed.

## How scoring works

1. **Hard filters** run first: target role, accepted term, degree level, US location, and experience level. Senior titles and roles requiring more than 2 years are dropped. A role also needs a positive entry-level signal: its title, a curated list, a stated requirement of 0–2 years, or entry-level wording in the description.
2. **Each criterion** scores 0–100, and the weights combine them into the priority.
3. **Missing data** scores a neutral 50 and shows as "unknown" in "Why this score?".
4. **Older postings** lose up to 10 points. There's no penalty for the first 60 days, and the full penalty applies from one year on.
5. **The Top 10** then shows one row per role with its other cities listed under it, and at most 2 rows per company unless there aren't enough companies to fill the list.
6. **Priority companies** go first. Their eligible jobs fill the list in score order before any other company's, still within the 2-per-company limit. This changes the order only, not anyone's score.

Once you apply to or dismiss a role, its other cities stay out of the Top 10 too. Uncheck or restore it to bring them back. Each city is still its own job, and the "Also" links open the others.

| Criterion | Weight | Based on |
|---|---:|---|
| Work-life balance | 35% | `company_ratings.csv`, otherwise work mode and wording in the posting |
| Salary | 25% | Pay in the posting, annualized at 40 hours × 52 weeks, against `salary_bands` |
| Experience fit | 20% | Share of the posting's named skills on your resume, adjusted for how entry-level it is |
| Company reputation | 12% | `company_ratings.csv`, then a small built-in list |
| Location | 8% | Remote, distance from home, and your city tiers |

Simplify listings have no description or salary. When one links to Greenhouse, Lever or Ashby, the refresh fetches the full posting once and saves it. This includes company-site links with a `gh_jid`, where it tries board names based on the company and domain. A job ID only resolves on its own board, so a wrong guess can't pull in another company's job. These postings go through the same filters, so a listing can drop out if it turns out to require too much experience. Set `fetch.enrich: false` in `config.yaml` to turn this off.

Listings on other platforms, such as Workday, have no public API, so they stay "unknown" on most criteria and score near 50. Jobs with real data usually rank above them. Adding a company to `company_ratings.csv` gives its jobs more data.

## Your data is safe

- Refreshing and rescoring never delete jobs, applications, stages, stage history, notes, company notes, cover letters or dismissals.
- **Dismiss** shows an Undo link right away, and the Dismissed page lets you restore a job any time.
- A job is marked **Possibly closed** only when its own board or repo was fetched successfully and no longer lists it. A failed fetch or a company you removed from `companies.yaml` closes nothing. If the job comes back, it reopens.
- Schema changes go through Alembic. `run.py` applies them at startup and first copies the database to `backups/`.
- Apply10 accepts connections only from this PC, and only at `127.0.0.1` or `localhost`, so other websites can't read its pages. Your details aren't encrypted, so anyone using your Windows account can read them.
- Everything is stored in `jobs.db`. Back up that file to keep your history.

To change the schema, edit `app/models.py`, then generate a migration:

```bash
alembic revision --autogenerate -m "describe the change"
```

## Adding a job source

1. Create `app/sources/mysource.py`:

   ```python
   from app.config import Settings
   from app.sources.base import Board, RawJob, Source, clean_html, parse_date
   from app.sources.http import CachedClient


   def parse(data: dict) -> list[RawJob]:
       return [
           RawJob(
               source="mysource",
               source_id=str(item["id"]),
               title=item["title"],
               company=item["company"],
               url=item["url"],
               location=item.get("location"),
               date_posted=parse_date(item.get("posted_at")),
               description=clean_html(item.get("description")),
           )
           for item in data["jobs"]
       ]


   class MySource(Source):
       name = "mysource"

       def skip_reason(self, settings: Settings) -> str | None:
           return None  # Return a reason to skip, such as a missing API key.

       def boards(self, client: CachedClient, settings: Settings) -> list[Board]:
           return [Board("mysource:all", lambda: parse(client.get_json("https://example.com/api/jobs")))]
   ```

2. Add `MySource()` to `all_sources()` in `app/sources/__init__.py`.
3. Run `python run.py --check-sources`.

Rules to follow:

- **Active listings only:** `boards()` should return only listings that are still open. Anything missing from a successful fetch of that `scope` counts as gone.
- **One scope per feed:** give each independent feed its own `scope`, so one failure can't close jobs from another.
- **Stopped early?** If a board couldn't read every listing, such as when it hit a page limit, return `PartialJobs(jobs)` from `app.sources.base`. Its jobs are saved, but none are marked closed.
- **Fetch through `client`:** it handles the rate limit, retries and caching for you.
- **Optional ranking:** add the source to `SOURCE_RANK` in `app/refresh.py` to set which source wins when listings merge. Lower wins.

## Data sources

| Source | Status | Notes |
|---|---|---|
| Greenhouse, Lever, Ashby | Live | Public job board APIs, driven by `companies.yaml` |
| SimplifyJobs | Live | `listings.json` on the `dev` branch of `Summer2027-Internships` and `New-Grad-Positions`. Full postings come from Greenhouse, Lever and Ashby where a listing links to them |
| Workday | Opt-in | Listed in `companies.yaml`. Often blocked by the site's security check. The parser is tested against sample data shaped like Workday's API, since live sites refused automated requests during testing |
| Adzuna, USAJOBS | Needs keys | Parsers are tested only against sample data written from their docs, not live responses |

## Layout

```
run.py            Entry point and commands
app/sources/      One module per job source, plus the shared HTTP client
app/scoring/      One module per criterion, plus engine.py to combine them
app/filters.py    Hard filters
app/dedupe.py     Normalization used to match jobs
app/refresh.py    Fetch, merge, close and rescore, plus the refresh schedule
app/tracking.py   Stage history, follow-ups, calendar files and Insights numbers
app/autofill.py   Which answer goes in which application field
extension/        Browser extension that fills the forms
app/letters.py    Cover letters, written by a local Ollama model
app/notify.py     Windows notifications
app/enrich.py     Full postings for listings that link to a public job board
app/web/          FastAPI routes, templates and static files
migrations/       Alembic migrations
tests/            pytest suite
```
