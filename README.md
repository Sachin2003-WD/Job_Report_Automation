# Daily Job Report

Runs on your laptop and costs nothing. Every morning it finds fresher software jobs, checks Gmail, and emails up to 10 jobs.

## Set up (Windows)

1. Install Python from https://www.python.org/downloads/ and tick **Add python.exe to PATH**.
2. Turn on 2-Step Verification in your Google account, then create an app password at https://myaccount.google.com/apppasswords
3. Recommended: get a free key at https://developer.adzuna.com. It is the easiest way to reach 10 jobs every day.
4. Unzip this folder somewhere permanent, such as `C:\daily-job-report`.
5. Open `profile.json` and check the email address, cities and skills.
6. Double-click `setup_windows.bat`. Paste the app password, look at the preview, then press Y to turn on the daily email.

**Upgrading from the old version:** copy these files over the old ones and keep your `settings.ini` and `state.json`.
If you changed `profile.json`, keep yours too.
Then run `setup_windows.bat` again so the back-up run times are added.

## Turn on LinkedIn and Naukri

The program never opens LinkedIn or Naukri, because they do not allow bots and may block the account. It reads the job alert
emails they send you. Both must send to the **same Gmail account you use in setup**.

**LinkedIn** (up to 20 alerts)
1. Open LinkedIn, then Jobs. Search `Java Developer` in `Bengaluru`.
2. Set the filter **Experience level: Entry level**. The program cannot see the experience in LinkedIn alerts, so this matters.
3. Turn on the **job alert** switch. Choose **Daily** and **Email**.
4. Repeat for Hyderabad, and for `Software Engineer` and `Full Stack Developer`.

**Naukri** (up to 5 alerts)
1. Open https://www.naukri.com/free-job-alerts
2. Enter the skills, the city, and **0 years** of experience, then your Gmail address.
3. Repeat for other skills or cities.

After the first alerts arrive, run `python job_report.py --check`. It shows how many alert emails and jobs it could read.
Leave the alerts in the Gmail inbox. If they go to Spam or are archived by a filter, the program cannot see them.

## What the email contains

| Section | Meaning |
|---|---|
| Urgent emails | Interview, test and deadline emails from the last 7 days |
| Best matches | Open to freshers, 60% skill match or more |
| Worth checking | Asks for 1 year, does not state experience, or matches 40-59%. The reason is shown as "Check first" |
| From LinkedIn and Naukri | Jobs from your alert emails, up to 10 extra. No match score, because alerts do not include the full ad |
| Still open | Sent in the last 21 days, still accepting applications, and no application email found |

It fills 10 places in that order, and LinkedIn and Naukri jobs can take it above 10. If fewer than 10 suitable jobs are open, it says so and does not add unsuitable ones.
If more than 10 are found, the rest are kept for the next days.

## profile.json

| Setting | What it does |
|---|---|
| `send_to` | Who receives the report |
| `jobs_per_email` | How many jobs to send |
| `include_linkedin_naukri_alerts` | `false` turns that section off |
| `alert_jobs_per_email` | The most LinkedIn and Naukri jobs in one email |
| `cities`, `include_remote_india` | Where to look |
| `batch_year` | Your graduation year. Ads for other batches are skipped |
| `min_salary_lpa` | Skips ads that state less than this |
| `best_match_percent`, `check_match_percent` | Limits for the two sections |
| `allow_ai_and_security_titles` | `true` also accepts AI, ML and security job titles |
| `must_mention_one_of` | An ad must name at least one of these skills |
| `my_skills` | Add a skill when you learn it |

## Commands

| Command | What it does |
|---|---|
| `python job_report.py --check` | Tests each company feed and Gmail |
| `python job_report.py --preview` | Shows the report without emailing it |
| `python job_report.py` | Sends today's report, once per day |

## Good to know

- `companies.json` lists the companies. If `--check` says FAIL for one, fix its id or delete the line. The id is in the careers
  address: `boards.greenhouse.io/ID`, `jobs.lever.co/ID`, `jobs.smartrecruiters.com/ID` or `ID.HOST.myworkdayjobs.com/SITE`.
- `skip_ids.json` lists job IDs never to show again.
- The match % compares skill words in the ad with your skills. It is a guide, not a judgement.
- LinkedIn and Naukri have fake ads too. Never pay anyone for a job, and check the job on the company's own site.
- If `alert_sample.txt` appears, the layout of an alert email could not be read. It helps to fix the reader. It may contain your name.
- `settings.ini` holds your app password as plain text. Never share it or upload it to GitHub.
- `log.txt` shows what happened on each run. To stop: open Task Scheduler and delete **Daily Job Report**.
