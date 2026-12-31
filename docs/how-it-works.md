# How Mosaic works

This explains the whole project: what it does, how the parts fit together, and why it is built this way.
For setup steps and day-to-day instructions, see the [README](../README.md).

## In one paragraph

Mosaic is a personal website that updates itself. You drop things into one Google Drive folder: photos, notes
and your LinkedIn profile. Once a day, a set of small programs called agents read that folder, decide what is
professional and what is personal, pick the best photos, write the text with AI, and publish the result. Other
agents check the site, explain what happened, repair what they can and tell you about the rest. Everything runs
on free tiers.

| You do | Mosaic does |
|---|---|
| Make a folder in Drive for each update and add photos or a note | Sorts it, picks photos, writes the text, chooses a layout, publishes it |
| Save your LinkedIn profile as a PDF or zip into Drive when it changes | Rebuilds the Professional page and its summary |
| Nothing | Puts a new quote on the home page every morning |
| Read a GitHub issue when something needs you | Checks itself, retries, rolls back and reports |

## The big picture

![Mosaic architecture](architecture.svg)

## Technical view

![Mosaic: technical view](technical.svg)

This second diagram is for whoever maintains the project. It shows where the code and content are stored,
where each pipeline runs and what starts it, the variables and secrets each one needs, the services they call,
and the Azure resources the site is deployed to.

There is no server and no database. The website is plain files (HTML, CSS and images) that are rebuilt from the
`content/` folder in the repository. Git is the database: every change to the site is a commit, so it can be
reviewed and undone.

## One day, step by step

The daily pipeline starts at 07:00 India time, and also after every code change. `mosaic/daily.py` runs these
steps in order. A failure in one step never stops the others.

1. **Check the live site.** Is yesterday's site still up and is it the latest version?
2. **Profile agent.** Find the newest LinkedIn file in Drive and update `content/profile.json`.
3. **Updates agent.** Turn each new or changed Drive folder into an update in `content/posts/`.
4. **Summary agent.** Rewrite the introductions of the Professional and Personal pages if their content changed.
5. **Quotes agent.** Fetch today's quote into `content/quote.json`.
6. **AI check.** Record whether the AI worked, so a missing or broken key is never silent.
7. **Build and verify.** Build the site into `dist/` and check every page, link and image.
8. **Save.** If the checks passed, commit `content/` to GitHub. That push starts the deploy pipeline.
9. **Inspector.** Write down what happened to every folder and what you should do.
10. **Healer.** Report problems in one GitHub issue, and suggest a fix if the problem is in the code.

The deploy pipeline (`azure-pipelines.yml`) then tests the code, builds the site, publishes it to Azure, checks
the live site, and rolls back to the last good version if that check fails.

## The agents

| Agent | Job | Uses AI | Code |
|---|---|---|---|
| Profile | LinkedIn PDF or zip to the Professional page | For PDFs only | `mosaic/linkedin_profile.py` |
| Updates | One Drive folder to one update | Yes | `mosaic/updates/agent.py` |
| Summary | Introductions for the two section pages | Yes | `mosaic/summary.py` |
| Quotes | Daily quote for the home page | No | `mosaic/quotes.py` |
| Verifier | Checks the built site and the live site | No | `mosaic/verifier.py` |
| Inspector | Explains every folder's status | No | `mosaic/inspector.py` |
| Healer | Reports problems, proposes code fixes | For code fixes | `mosaic/healer.py` |
| Watchdog | Notices when the daily run or the site stops | No | `mosaic/watchdog.py` |

### Profile agent

It looks in every folder for a LinkedIn file and uses the newest one.

- **Zip** (LinkedIn's data download): read by plain code. Only five CSV files are opened (profile, positions,
  education, certifications, skills) and only named columns are kept, so messages, contacts, address and birth
  date are never read.
- **PDF** (LinkedIn's "Save to PDF", named `Profile.pdf`): the text is extracted, the email address and phone
  number are removed, and the AI sorts the rest into fields. Then every value the AI returned is compared with
  the PDF. Anything that is not in the PDF word for word is dropped, so the AI cannot invent a job or a skill.
  The same PDF is only sent to the AI once.

### Updates agent

For each folder in the shared Drive folder:

1. **Collect** photos (JPG, PNG, WebP, HEIC) and notes (Google Doc, `.txt`, `.md`), including those in folders
   inside it. Other file types are ignored.
2. **Skip** it if nothing changed since last time, if files were added in the last 10 minutes, or if the note
   contains `#nosite` (which also removes an update that is already published).
3. **Sort** it into professional or personal. Your own choice wins: `#professional` or `#personal` in the note,
   then one of those words in the folder name, then what was decided before. Otherwise the AI decides.
4. **Wait**, for personal updates only, until 7 days after the last photo, so the site never shows that you are
   away from home.
5. **Choose photos** (`mosaic/updates/photos.py`). Each photo gets a sharpness and exposure score. Blurry
   photos, near-duplicates and photos under 800 pixels are dropped. At most 10 are kept, spread across the whole
   period so one day cannot fill the page. This is ordinary code: photos are never sent to an AI.
6. **Clean photos.** Each is resized to 1600 pixels and saved as a new image holding only pixels, so GPS
   location and all other hidden data are gone.
7. **Write the text** (`mosaic/updates/story.py`). The AI gets the section, the folder's title, the month and
   your note, and returns a title, a one-line summary and the text. Without a note it writes a sentence or two
   from the title and month alone. Notes over 1,500 characters are published word for word.
8. **Save** `content/posts/<id>.json` last, so a run that fails halfway is simply repeated.

If the AI is unavailable, your own words are published and the update is tried again on every run until the AI
has written it.

### Summary agent

It writes two or three sentences for the top of each section page, using only what is already public on the
site: update titles and text, plus your headline, about text, job titles, employers, certifications and skills
for the professional page. Your name is not sent. A summary is rewritten only when its content changes.

### Quotes agent

It reads the Wikiquote pages of B. R. Ambedkar and Osho and picks one quote a day, alternating between them.
A quote is only used if Wikiquote lists a source under it, it is 40 to 280 characters long, it ends as a full
sentence, and it does not match the `AVOID` list (crude words, communities, politics, sex). The pick depends
only on the date, so it is the same all day. If Wikiquote is unreachable, the last quote stays.

### Verifier

Before publishing it checks that the three main pages exist, every page has content, every image has a
description, no link is broken, and the site fits the free plan. After a deployment it loads the live pages,
samples images, checks the security headers and confirms the live version is the one just deployed.

### Inspector, Healer and Watchdog

See [Self-healing](#self-healing).

## Where things are stored

| Path | What it holds | Written by |
|---|---|---|
| `content/posts/*.json` | One update each: section, date, title, summary, text, image list | Updates agent |
| `content/media/*.jpg` | Cleaned photos | Updates agent |
| `content/profile.json` | Name, headline, about, experience, education, certifications, skills | Profile agent |
| `content/summaries.json` | The two page introductions | Summary agent |
| `content/quote.json` | Today's quote, author and source link | Quotes agent |
| `site.json` | Site title, tagline and section headings | You |
| `dist/` | The built website (not in Git) | `mosaic/build.py` |
| `preview/` | Content made by local runs (not in Git) | `mosaic/local.py` |

Every loader treats a damaged file as "missing" and reports it, so one bad file can never take the site down.

## The website

`mosaic/build.py` turns `content/` into static pages using the templates in `templates/`.

| Page | Shows | Look |
|---|---|---|
| Home | Today's quote, your name, role and tags, doors to Work and Life, latest updates | Dark and reflective, serif type, slow rings behind the quote |
| Professional | AI summary, counts, about, updates, experience timeline, with skills, certifications and education beside it | Data console: grid, monospace |
| Personal | Summary, a moving word strip, the latest story large, then the rest | Sports poster: stripes, bold italic headings |
| One page per update | Text and photos | Follows its section |

Each update gets a layout from its content: **article** (no photos), **feature** (one or two) or **gallery**
(three or more). Every page uses the same card grid. On cards, every picture fills the same 4:3 frame. On an
update's own page, every picture is shown whole at the same height. The site uses no JavaScript and no cookies, and loads nothing from other
sites: its four open-licensed fonts are bundled in `static/fonts/`. Its security headers
(`static/staticwebapp.config.json`) only allow content from the site itself.

## How AI is used, and kept honest

All AI calls go through `mosaic/gemini.py`, which uses Gemini's free tier and retries brief failures. The key
and the model are settings, `GEMINI_API_KEY` and `GEMINI_MODEL`: pipeline variables in Azure DevOps, and lines
in `.env` for local runs. The Inspector shows which model was used and whether it answered.

| Where | What the AI gets | What keeps it honest |
|---|---|---|
| Sorting an update | Folder title and note | It may answer "unsure"; your own choice always wins |
| Writing an update | Section, title, month, note | Told to use only those facts; length limits; long notes kept word for word |
| Reading a LinkedIn PDF | PDF text without email or phone | Every returned value must appear in the PDF |
| Page summaries | What is already public on the site | Told to use only those facts; length limits |
| Suggesting a code fix | The error and up to 3 code files | Must pass all tests; never merged automatically |

The AI never receives photos, your email address, your phone number or any key. If the AI key is missing or every
request fails, the run reports a problem instead of quietly publishing unwritten text.

## Privacy

- **Drive access is read-only** and limited to the one folder you share with the service account.
- **Photos** are chosen on the pipeline machine and stripped of location data before they are saved.
- **Personal updates wait 7 days**, so the site does not reveal that you are travelling.
- **The repository is public.** Everything in `content/` is visible, and removed updates stay in Git history.
- **Logs and GitHub issues never contain folder names or note text.** Unpublished folders are referred to by
  number. Names and reasons appear only on the run's summary page in Azure DevOps, which needs a sign-in.
- **Gemini's free tier** may use what it is sent to improve Google's products, and human reviewers may read it.
  That is why only text meant for the public site is sent.
- **Secrets** live in Azure DevOps (secret variables and a secure file) and, for local runs, in `.env`, which
  Git ignores.

## Self-healing

Problems are handled at the lowest level that can deal with them.

| Level | Example | What happens |
|---|---|---|
| Retry | A service is briefly down | Retried within the run, then on the next run |
| Isolate | One folder or one agent fails | The others carry on |
| Fall back | The AI or Wikiquote is unavailable | Your own words or the last quote are used, and it is tried again later |
| Refuse | The new site fails its checks | Nothing is published |
| Roll back | The live site fails after a deployment | The last good version (Git tag `last-good`) is redeployed |
| Propose | A bug in the code | The Healer opens a pull request with a tested fix for you to review |
| Tell you | An expired key, an unusable folder | One GitHub issue lists what needs you |
| Outside check | The daily run itself stops | The Watchdog opens a GitHub issue within about 36 hours |

**How problems are described.** Every agent returns a list of `Problem` objects (`mosaic/health.py`), each of
one kind: `owner` (you need to fix something), `temporary` (likely to pass by itself) or `bug` (the code needs
changing). Agents also record a `Status` for every item they looked at.

**Inspector.** It turns those statuses into a table on the run's summary page: each folder, its status, the
reason and what to do. It also keeps one public GitHub issue, "Mosaic status", with the time of the last run,
the number of problems, whether the AI is working, and how many folders are on the site.

**Healer.** It keeps one issue, "Mosaic needs attention", open while there are problems and closes it when they
are gone. For a `bug`, it sends the error and the files involved to the AI, applies the suggested edits to a
copy, runs the full test suite without any keys, and opens a pull request if the tests pass. It never merges,
cannot edit its own safety code, and suggests each fix only once.

**Watchdog.** It runs on GitHub Actions, apart from Azure DevOps, so it still works when Azure does not. It
reads the "Mosaic status" issue and loads the live site. If the daily run has been silent for 36 hours or the
site is broken, it opens an issue as GitHub's bot, which GitHub can email you about.

## The three pipelines

| Pipeline | Runs | Does |
|---|---|---|
| `azure-pipelines-daily.yml` | 07:00 India time and after code changes | Runs the agents, commits content, Inspector, Healer |
| `azure-pipelines.yml` | After every push | Tests, builds, creates the Azure resources, deploys, verifies, rolls back |
| `.github/workflows/watchdog.yml` | 09:47 India time | Checks the daily run and the live site from outside |

The daily pipeline ignores commits that only change `content/`, so its own commits never start it again.
The Azure resources are defined in `infra/main.bicep`: a free Static Web App and a budget alert.
The variables each pipeline needs are listed in the [README](../README.md).

## Staying free

| Service | Free allowance | What Mosaic uses |
|---|---|---|
| Azure Static Web Apps | 100 GB traffic a month, 250 MB per site | A small static site; the Verifier stops it growing past 230 MB |
| Azure DevOps | 1,800 pipeline minutes a month | A few minutes for each daily run and each deployment |
| GitHub and GitHub Actions | Free for public repositories | Code, content, issues and one short daily job |
| Gemini API | A daily request limit that Google changes | A handful of requests, only when content changes |
| Google Drive API, Wikiquote | Free | A few requests a day |

Free tiers change. The Azure budget alert emails you if anything is ever charged, and the AI model is one
setting (`GEMINI_MODEL`).

## Running and testing on your computer

`mosaic/local.py` runs the same agents as the daily pipeline, but reads from a made-up folder, a folder on your
computer or your real Drive, and writes only to `preview/` and `dist/`. Its web server sends the same security
headers and 404 page as Azure. See the README for the four `make` commands.

The tests in `tests/` cover every agent, including what happens when the AI, Drive, GitHub or Wikiquote fail.
They also check that the pipeline files are valid and only run code that exists. `make check` runs them and
then runs every agent on made-up content.

Only the real services can prove the Azure deployment, the rollback, saving to GitHub and the schedules.

## File map

| Path | Purpose |
|---|---|
| `mosaic/daily.py` | The daily run: calls each agent in order |
| `mosaic/updates/agent.py`, `photos.py`, `story.py`, `drive.py` | Updates agent: folders, photo choice, text, Drive access |
| `mosaic/linkedin_profile.py` | Profile agent |
| `mosaic/summary.py`, `mosaic/quotes.py` | Summary and Quotes agents |
| `mosaic/gemini.py` | The only place that calls the AI |
| `mosaic/build.py`, `mosaic/posts.py` | Site builder and the update format |
| `mosaic/verifier.py`, `mosaic/inspector.py`, `mosaic/healer.py`, `mosaic/watchdog.py` | Checking and healing |
| `mosaic/health.py`, `mosaic/github.py`, `mosaic/config.py` | Problem reports, GitHub calls, settings |
| `mosaic/local.py` | Local runs |
| `templates/`, `static/style.css` | Page layouts and the three looks |
| `content/`, `samples/` | Real content, and made-up content for previews and tests |
| `infra/main.bicep` | Azure resources |
| `tests/` | The test suite |

## Settings you can change

| Setting | Where | Now |
|---|---|---|
| Site title, tagline, section headings | `site.json` | |
| Daily run time | `azure-pipelines-daily.yml` | 07:00 India time |
| Wait before a personal update is published | `QUIET_PERIOD` in `mosaic/updates/agent.py` | 7 days |
| Photos per update, photo size | `MAX_CHOSEN`, `WEB_LONG_SIDE` in `mosaic/updates/photos.py` | 10, 1600 pixels |
| Quote authors, length and filter | `AUTHORS`, `MIN_LENGTH`, `MAX_LENGTH`, `AVOID` in `mosaic/quotes.py` | |
| AI model and key | `GEMINI_MODEL` and `GEMINI_API_KEY`, as pipeline variables and in `.env` | `gemini-3.5-flash-lite` |
| Most updates shown | `MAX_POSTS` in `mosaic/build.py` | 200 |

## Known limits

- **LinkedIn and Google Photos cannot be read automatically.** LinkedIn offers no profile or post API for most
  countries, and Google Photos only shows an app the photos it uploaded itself. That is why you save a LinkedIn
  file and copy photos to Drive by hand.
- **"Best photo" means sharp, well lit and varied.** The agent cannot tell which moments matter to you.
- **The AI only knows what you tell it.** Without a note, an update gets one plain sentence.
- **Quotes are picked automatically.** The filter is a word list, so read the home page now and then.
- **A deleted Drive folder does not remove its update.** Use `#nosite`.
- **Videos, PDFs other than a LinkedIn profile, and Word files are ignored.**
- **A LinkedIn PDF lists only your top skills.** The zip has all of them.
- **Tokens expire.** The GitHub token needs replacing when it runs out; the Healer and Watchdog will say so.
