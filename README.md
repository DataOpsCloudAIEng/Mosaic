# Mosaic

A personal website that shows a LinkedIn profile with professional and personal
updates, all taken from one shared Google Drive folder. New content is picked up once a day. It is designed to run entirely on free tiers.

## How it works

For the full explanation of the design, see [docs/how-it-works.md](docs/how-it-works.md).

![Mosaic architecture](docs/architecture.svg)

For where everything runs and how it is configured, see the [technical view](docs/technical.svg).

| Agent | What it does | Code |
|---|---|---|
| Profile | Turns a LinkedIn data download into the Professional page | `mosaic/linkedin_profile.py` |
| Updates | Turns each Google Drive folder into a professional or personal update | `mosaic/updates/` |
| Verifier | Checks the site before and after it goes live | `mosaic/verifier.py` |
| Summary | Writes a short introduction for the Professional and Personal pages | `mosaic/summary.py` |
| Quotes | Picks a daily quote by B. R. Ambedkar or Osho from Wikiquote for the home page | `mosaic/quotes.py` |
| Inspector | Explains what happened to every folder | `mosaic/inspector.py` |
| Healer | Reports problems and suggests code fixes | `mosaic/healer.py` |
| Watchdog | Raises the alarm if the daily run or the site stops | `mosaic/watchdog.py` |

`azure-pipelines-daily.yml` runs the agents every morning and after every code change (`mosaic/daily.py`),
and commits new content.
That push starts `azure-pipelines.yml`, which deploys the site.

### What heals by itself

| Problem | Response |
|---|---|
| A service is briefly down | Retried within the run, then again the next day |
| One folder or agent fails | The others carry on |
| The AI is unavailable | Your own words are published and the AI is tried again on every run; after 3 days you are asked to sort the folder yourself |
| The AI key is missing or refused | Reported as a problem, so text is never silently left unwritten |
| You were still adding files | The run waits 10 minutes and looks again |
| Photos are in a folder inside the folder | They are found anyway |
| The daily run itself stops | The Watchdog opens a GitHub issue within about 36 hours |
| The new site fails its checks | It isn't published |
| The live site fails its checks after a deployment | The last good version is put back |
| A bug in the code | The Healer suggests a tested fix as a pull request, **which you review and merge** |

Whatever is left is listed in one GitHub issue, "Mosaic needs attention", which closes once the problem is gone.

### Why isn't my update on the site?

Open the latest daily run in Azure DevOps. Its summary page lists every folder, its status and what to do.
The open GitHub issue "Mosaic status" shows totals only, because anyone can read it. Both say whether the
AI is working.

The Watchdog runs on GitHub Actions, separately from Azure DevOps. GitHub pauses it after 60 days without any
commit; the Inspector tells you if that happens.

## Run it on this computer

You need Python 3.12 or later. The first command sets everything up. Nothing here publishes anything.

| Command | What it does |
|---|---|
| `make check` | Tests everything: the unit tests, then every agent on made-up content |
| `make demo` | Shows the site with made-up content |
| `make preview FOLDER=~/Mosaic` | Shows the site with your own folder |
| `make drive` | Shows the site with your real Google Drive folder |

The last three serve the site at http://127.0.0.1:8000 and print what the Inspector, Healer and Verifier say.
They run the same agents as Azure, and the local server uses the same security headers and 404 page.

**Your own folder** is laid out like the one in Drive: one folder per update, with photos, `.txt` or `.md` notes,
or a LinkedIn zip. Google Docs can't be read from a local folder. Keep it outside this project, because the
repository is public. Waiting times are skipped so you see everything; add `LIVE=1` to apply them.

**AI text and real Drive** are optional. Copy `.env.example` to `.env`, which Git ignores, and fill in what you need.
The AI key and model are `GEMINI_API_KEY` and `GEMINI_MODEL`, the same names as the pipeline variables.
Keep the Google key file outside this project.

**Only the real services can test** the Azure deployment and rollback, saving to GitHub, the GitHub issues, the
schedule and the Watchdog.

Change the site's title, tagline and the headings of each section in `site.json`.

## Add an update

Everything goes into one shared Google Drive folder, `Mosaic`. **Make a new folder inside it for each update**
and put in any of these:

- photos (JPG, PNG, WebP or HEIC)
- a note about it, as a Google Doc, `.txt` or `.md` file
- a LinkedIn download (see below)

The daily run then:

- **sorts it** into professional or personal
- **picks up to 10 photos**, dropping blurry, duplicate and very small ones, and removes GPS and other hidden data
- **writes the text with AI** from your note; without a note the AI writes a sentence or two from the folder name
  and month, and notes over 1,500 characters stay as written
- **chooses a layout**: an article without photos, a feature with one or two, or a gallery with more

Professional updates go live on the next run. Personal ones wait until 7 days after the last photo (or after the
note was added, if there are no photos), so the site doesn't show that you are away.

| To do this | Do that |
|---|---|
| Choose the section yourself | Put `professional` or `personal` in the folder name, or `#professional` or `#personal` in the note |
| Set the date | Start the folder name with it: `2026-12 Goa` or `2026-12-05 Azure talk` |
| Change an update | Edit the files in its folder |
| Hold back or remove an update | Put `#nosite` in its note |

Deleting a Drive folder does not remove its update. Removed updates stay in the Git history.

Photos are never sent to an AI service. **Folder names and notes are sent to Gemini**, whose free tier may use them
to improve Google's products and may show them to human reviewers, so keep private details out of them.

To see an update before it is published, use `make preview` or `make drive`.

### Connect Google Drive

1. At https://console.cloud.google.com, create a project and enable the **Google Drive API**. No billing account is needed.
2. Create a **service account** with no roles, then create a JSON key for it.
3. In Drive, share your `Mosaic` folder with the service account's email address as **Viewer**.
   It can see only what you share with it.
4. At https://aistudio.google.com, create a Gemini API key in a project without billing, so it cannot be charged.
5. In Azure DevOps, under **Pipelines > Library > Secure files**, upload the JSON key as `google-service-account.json`,
   then delete your local copy.

Then follow **Set up the daily run** below.

## Page summaries

The Summary agent writes a short introduction at the top of the Professional and Personal pages. It uses only
what is already on the site: your updates and, for the professional page, your headline, about text, job titles,
employers, certifications and skills. Those are **sent to Gemini**; your name and photos are not. A summary is
rewritten only when that content changes, and the last one stays if the AI is unavailable.

To change a summary yourself, edit `content/summaries.json` on GitHub. It is kept until the content changes.

## The daily quote

Each morning the Quotes agent reads the Wikiquote pages for B. R. Ambedkar and Osho and puts one quote on the
home page, alternating between them. It only uses quotes that Wikiquote lists with a source, between 40 and 280
characters, and leaves out crude ones and ones about communities, politics and sex (the `AVOID` list in `mosaic/quotes.py`).
If Wikiquote can't be reached, the last quote stays.

The choice is automatic, so read the home page now and then. To replace a quote, edit `content/quote.json`
on GitHub; it stays until the next morning.

## Update your LinkedIn profile

LinkedIn's API doesn't offer your experience, education or skills in most countries, but you can get them
yourself in two ways. Put either file in a new folder inside your shared `Mosaic` folder whenever your profile
changes; the next run updates the site from the newest one.

| | PDF (quickest) | Zip (most complete) |
|---|---|---|
| How | On your profile: **More > Save to PDF**. Keep the name `Profile.pdf`. | **Settings & Privacy > Data privacy > Download your data**; choose only Profile, Positions, Education, Skills and Certifications, not the larger archive. LinkedIn emails a link within minutes. |
| Read by | The AI, which sorts the text into sections. Anything it returns that is not word for word in the PDF is dropped. | Plain code, with no AI. |
| Contains | Your top skills only. | All your skills, and certification dates and links. |

The site shows your name, headline, summary, experience, education, certifications and skills, including any you
hide on LinkedIn. It never shows your address, birth date, email, phone number, messages or contacts. A PDF's text
is **sent to Gemini** with the email address and phone number removed.

Check the result first with `make preview` or `make drive`.

## Deploy to Azure

1. In your own Azure subscription, create a resource group named `rg-mosaic`.
2. In Azure DevOps, create an Azure Resource Manager service connection named `mosaic-azure`,
   limited to that resource group.
3. Create a pipeline from `azure-pipelines.yml` in the GitHub repository.
4. Add the pipeline variables `ALERT_EMAIL` and `BUDGET_START_DATE` (first day of the current
   month, such as `2027-01-01`). Do not change the date later.
5. Run it. If it reports no hosted parallelism, request the free grant from Microsoft.

The budget only sends alerts; it does not stop spending.

After each deployment the Verifier checks the live site. A version that passes gets the git tag `last-good`,
which is what a rollback restores. The very first deployment has nothing to roll back to.

## Set up the daily run

Do this after the first deployment.

1. On GitHub, create the label `mosaic-health`.
2. Create a fine-grained GitHub token for this repository only, with read and write access to **Contents**,
   **Issues** and **Pull requests**. Note when it expires.
3. In Azure DevOps, create a second pipeline from `azure-pipelines-daily.yml` with these variables:

| Variable | Value | Secret |
|---|---|---|
| `GITHUB_TOKEN` | The token from step 2 | Yes |
| `DRIVE_FOLDER_ID` | Last part of the Drive folder's web address | |
| `GEMINI_API_KEY` | Your Gemini key | Yes |
| `GEMINI_MODEL` | Optional. The Gemini model that writes the text; the default is `gemini-3.5-flash-lite` | |
| `SITE_URL` | The website's address, starting with `https://` | |

4. The secure file `google-service-account.json` must exist before the first run.
5. The pipeline's GitHub connection needs write access, and `main` must accept its pushes.
6. In Azure DevOps, add a notification for failed builds. GitHub doesn't email you about issues created with
   your own token unless you turn on notifications for your own updates.

An agent whose variables are missing is skipped, so you can connect them one at a time. The exception is
`GEMINI_API_KEY`: without it the run reports a problem, because nothing would be written by AI.
