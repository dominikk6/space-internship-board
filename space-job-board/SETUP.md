# Setting up your space internship board

What this does: once a day, GitHub runs `board.py` for free. It checks the job
sites of the Space Bandits startups in the US and Western Europe, keeps
engineering internships (no software, firmware or electrical roles), and
rewrites `README.md` with a table of openings. New ones are marked NEW for 7 days.

## One-time setup (about 15 minutes)

1. **Get the company list.** Go to https://www.spacebandits.io/data, enter your
   email, and download the companies CSV (not the funding file). Rename it to
   `spacebandits_companies.csv` and put it in this folder's `data` folder.
2. **Make a GitHub account** at https://github.com/signup (free) if you don't
   have one.
3. **Create the repository.** Click **+** (top right) > **New repository**.
   Name it `space-internship-board`, choose **Public**, leave every box
   unticked, and click **Create repository**.
4. **Upload the files.** On the new empty repository page, click
   **uploading an existing file**. Open this `space-job-board` folder in File
   Explorer, select everything inside it (including the `data` folder), drag it
   into the browser, then click **Commit changes**.
   **Add the daily schedule.** In the repository click **Add file** >
   **Create new file**. In the name box type exactly
   `.github/workflows/update.yml` (the slashes create the folders). Open
   `update-workflow.yml` from this folder in Notepad, copy everything, paste it
   into the big text box, and click **Commit changes**.
5. **Let the robot save its results.** In the repository go to **Settings** >
   **Actions** > **General**, scroll to **Workflow permissions**, choose
   **Read and write permissions**, and click **Save**.
6. **Run it once.** Open the **Actions** tab. If GitHub asks, click to enable
   workflows. Click **Update job board** on the left, then **Run workflow** >
   **Run workflow**. The first run takes 10–20 minutes, because it searches
   every company's website for its job site.
7. **Send Claude the repository link** (for example
   `https://github.com/yourname/space-internship-board`). Claude will read the
   board at the start of each internship search.

After that it updates itself every morning. Nothing on your computer needs to
stay on.

## Fixing a company it can't find

After the first run, `data/ats_map.csv` lists every company. Rows with an empty
`ats` column are companies whose job site wasn't found automatically. If you
find one yourself, add a line to `data/ats_overrides.csv`:

```
name,ats,slug
Example Space,greenhouse,examplespace
```

`ats` is one of: greenhouse, lever, ashby, workable, smartrecruiters,
recruitee, personio, bamboohr, workday. The `slug` is the company's name in that site's
link, e.g. `jobs.ashbyhq.com/`**`examplespace`**.

For Workday, open any of the company's job links and copy three parts of the
address into the slug, separated by `|`:
`https://`**`boeing.wd1.myworkdayjobs.com`**`/`**`EXTERNAL_CAREERS`**`/job/...`
becomes `boeing.wd1.myworkdayjobs.com|boeing|EXTERNAL_CAREERS` (host, the
first word of the host, then the site name). Many big companies show jobs on
their own careers page and only send you to Workday when you click Apply, so
look at the Apply link's address.

Companies on other job sites (Taleo, iCIMS, Eightfold, Oracle, their own
custom pages) can't be read automatically.

## Changing what it keeps

Edit `config.json`: countries, locations, the words that mark an internship,
and the words to include or exclude in job titles.

## Credit

Company list from the Space Bandits space startup dataset,
https://www.spacebandits.io/data (free to use with attribution, which the
README includes).
