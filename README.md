# Daily Job Report

Runs on your laptop and costs nothing. Every day at 11:00 AM it sends two emails:

1. **Career Pages**: jobs taken directly from company career pages.
2. **Job Websites**: jobs from LinkedIn, Naukri, Indeed, Foundit and others, plus Adzuna.

Each job shows the salary, skills expected, experience, location and anything else the ad mentions (degree, batch, work mode,
shift, bond, marks, last date), grouped by company.

## Set up (Windows)

1. Install Python from https://www.python.org/downloads/ and tick **Add python.exe to PATH**.
2. Turn on 2-Step Verification in your Google account, then create an app password at https://myaccount.google.com/apppasswords
3. Recommended: get a free key at https://developer.adzuna.com. It adds many jobs to the second email.
4. Unzip this folder somewhere permanent, such as `C:\daily-job-report`.
5. Open `profile.json` and check the email address, cities, batch year and skills.
6. Double-click `setup_windows.bat`. Paste the app password, look at the two previews, then press Y to turn on the daily emails.

**Upgrading from the old version:** copy these files over the old ones and keep your `settings.ini` and `state.json`.
Then run `setup_windows.bat` again, so the new times are used.

## When the emails are sent

| Time | What happens |
|---|---|
| 10:40 AM | Starts collecting jobs |
| 11:00 AM | Sends both emails |
| 12:00 PM, 3:30 PM, 8:30 PM | Backups. They send only an email that did not go out, and stop at once if both did |

- The laptop must be on, or asleep and plugged in, and you must be signed in. If it was off, the emails go out soon after you turn it on.
- Windows can block waking from sleep: Control Panel > Power Options > Change plan settings > Advanced > Sleep > Allow wake timers.
- To change the times, edit `send_time` and `backup_times` in `profile.json`, then right-click `schedule.ps1` and choose **Run with PowerShell**.

## The rules

- **Experience:** only 0-1, 0-2 and 0-3 years, 0+ years, or ads that clearly say freshers. An ad for 1-3 years, 1+ years or 0-5 years is skipped.
- **Experience not stated:** left out of the Career Pages email, which says how many were left out. In the Job Websites email these jobs go in a
  separate "Confirm the experience" section, because LinkedIn alerts never show it and Adzuna shows only part of the ad.
- **Salary:** skipped when the ad gives a salary that starts below 4 LPA. Many ads give no salary, and those show "Not disclosed".

## Add more companies

`companies.json` has 393 companies. `more_companies.txt` has 190 more names to try, mostly startups. Setup tests each one from your laptop and adds
only those that answer and have jobs in India. Many startups use a careers system this program cannot read, so expect only some of them to be added.
To add your own, write names in `more_companies.txt` and run `python job_report.py --find`. Run it again every month.
Added companies are saved in `my_companies.json`. Delete a line there to remove one.

## Turn on the job websites

The program never opens these websites, because most do not allow bots and may block the account. It reads the job alert emails they send you.
They must go to the **same Gmail account you use in setup**, and stay in the inbox.

- **LinkedIn:** open Jobs, search `Java Developer` in `Bengaluru`, set **Experience level: Entry level**, then turn on the **job alert** switch (Daily, Email).
  Repeat for Hyderabad, and for `Software Engineer` and `Full Stack Developer`.
- **Naukri:** open https://www.naukri.com/free-job-alerts, then enter the skills, the city and **0 years** of experience.
- **Indeed, Foundit, Instahyre, Internshala, Wellfound, Glassdoor, Hirist, Cutshort, TimesJobs, Shine, Freshersworld, Apna, Unstop:** sign up, search for
  the job you want and turn on daily email alerts. Use only the ones you like.

Next day, run `python job_report.py --check`. It shows how many jobs it could read from each website.

## profile.json

| Setting | What it does |
|---|---|
| `send_to`, `also_send_to` | Who receives the emails. Example: `"also_send_to": ["second@gmail.com"]` |
| `send_time`, `backup_times` | When they are sent, in 24-hour time |
| `max_experience_years` | `3` accepts 0-1, 0-2 and 0-3. `2` accepts only 0-1 and 0-2 |
| `min_salary_lpa` | Skips ads whose salary starts below this |
| `batch_year` | Your graduation year. Ads for other batches are skipped |
| `cities`, `include_remote_india` | Where to look |
| `max_days_old` | How old a new job can be |
| `jobs_per_email`, `website_jobs_per_email` | The most jobs in each email |
| `career_jobs_without_experience` | `true` also shows career page jobs that do not state experience |
| `website_jobs_without_experience` | `false` hides the "Confirm the experience" section |
| `job_websites` | Which alert emails to read. For another website, add its address, such as `"example.com"` |
| `min_match_percent` | The lowest skill match to show |
| `allow_ai_and_security_titles` | `true` also accepts AI, ML and security job titles |
| `must_mention_one_of` | An ad must name at least one of these skills |
| `my_skills` | Your skills. Add one when you learn it |

## Commands

| Command | What it does |
|---|---|
| `python job_report.py --find` | Tests the names in `more_companies.txt` and adds the ones that answer |
| `python job_report.py --check` | Tests each company feed and Gmail |
| `python job_report.py --preview` | Opens both emails without sending them |
| `python job_report.py` | Sends today's emails now, once per day |
| `python job_report.py --force` | Sends them again |

## Good to know

- If `--check` says FAIL for a company, fix its id or delete the line. The rest of the report still works.
- `skip_ids.json` lists job IDs never to show again.
- The match % compares skill words in the ad with your skills. It is a guide, not a judgement.
- Job websites have fake ads too. Never pay anyone for a job, and check the job on the company's own site.
- If `alert_sample.txt` appears, the layout of an alert email could not be read. It helps to fix the reader. It may contain your name.
- `settings.ini` holds your app password as plain text. Never share it or upload it to GitHub.
- `log.txt` shows what happened on each run. To stop: open Task Scheduler and delete **Daily Job Report**.
- The GitHub schedule in `.github/workflows` is turned off, because the laptop sends the emails.
