import HelpPage from '@/components/facons/HelpPage'

// Get Data — canonical spec: frontend/public/docs/manual/get_data.md.
const SECTIONS = [
  {
    id: 'what', emoji: '📥', title: 'What Get Data does',
    lead: 'It brings data **into** local SQL (Rep_data) from outside sources, on a schedule, when the source changes, or on demand, and records every run.',
    bullets: [
      'Phase 1 is **Snowflake**: create a view, then a sync job copies it into a local table — **GD_SF_** + name by default. Each job can change the prefix or switch it off (e.g. to load straight into an existing input table, after ticking **Replace this existing table**).',
      'Excel, DataV2 and SAP follow in later phases, into the same jobs and history.',
      'All times are **IST**.',
    ],
  },
  {
    id: 'screens', emoji: '🧭', title: 'The screens',
    rows: [
      ['Overview', 'Sources, today’s runs, what runs next, and recent failures.'],
      ['Snowflake Views', 'Write a SELECT, **validate** it, preview 100 rows, then create it as a view in V2RETAIL.ARS_GETDATA. You can also browse every Snowflake schema read-only.'],
      ['Sync Jobs', 'Which view goes to which local table, how it loads, and when. **Run now** starts a run straight away. **Last run** shows how long it took — for a job with Keep archive, the Get Data time and the Archive time apart. Jobs are grouped by **category**: pick one at the top, fold a group, rename it from its heading, or use 🏷 on a job to move it.'],
      ['Run History', 'Every run with AUTO / MANUAL, who ran it, rows from Snowflake, rows loaded, time taken (Get Data and Archive apart) and any error. Filter by category or job. Export to Excel.'],
      ['Failure Tracker', 'Every failure as an incident: why, how long, who got the job loading again and when, and the root cause / permanent fix. Excel report by incident, failed run and reason.'],
      ['Archive', 'The dated copies kept by jobs with **Keep archive** on: every date with its rows and totals (big moves flagged), one date grouped or row by row, and two dates compared — new, gone and changed rows. Download as Excel. The tab **Changes** lists what each load changed, for jobs with **Keep change history** on.'],
    ],
  },
  {
    id: 'archive', emoji: '🗄️', title: 'Keep archive — back-dated data',
    lead: 'A job’s local table holds only the latest load. Tick **Keep archive** on the job to keep a copy of each day, e.g. MSA stock for the last 30 days, to look back and validate.',
    rows: [
      ['Where', 'Copies go to **<local table>__ARCH** (e.g. GD_SF_MSA__ARCH), compressed, with the column **_GD_SNAP_DATE** = the date of the copy. In SQL: SELECT * FROM GD_SF_MSA__ARCH WHERE _GD_SNAP_DATE = \'2026-11-05\'.'],
      ['When', 'At the end of every **successful** run. A failed run copies nothing, so the archive only holds loads whose row count matched Snowflake.'],
      ['Which date', 'The newest value of the job’s **date column** (MSA stock: DATE — the stock date, the day before the run), else the run day in IST. A re-run with the same date **replaces** that date’s copy — never two copies of one day.'],
      ['How long', '**Keep N days** (default 30, up to 366): after each copy, dates older than N days before the newest copy are deleted. A job that stops running keeps its last copies.'],
      ['If the copy fails', 'The load is kept; the run’s message says “Archive failed: …” and Run History shows it.'],
      ['Time it takes', 'Shown apart from the load: Sync Jobs › Last run and Run History say e.g. “Get Data 5m 59s · Archive 4m 43s”, so a slow day can be put on the load or on the copy.'],
      ['Columns', 'Follow the local table: new columns are added, wider ones widened, dropped ones stay (blank on newer dates).'],
      ['Compare two dates', 'Rows are matched on the **key** columns (blank matches blank; rows repeating a key are added up). **New** = only on the second date, **Gone** = only on the first, **Changed** = a total or another column differs.'],
      ['Deleting the job', 'Ticking “also drop the local table” drops the archive too; otherwise both stay.'],
    ],
  },
  {
    id: 'changes', emoji: '🔎', title: 'Keep change history — what changed',
    lead: 'Tick **Keep change history** on a job to record what each load changed, e.g. an article’s MAJ_CAT was L_LEGGING and is now B-L_LEGGING. It works on its own; **Keep archive** is not needed.',
    rows: [
      ['Where to see it', 'Archive › **Changes**: date, key, column, old value, new value. Click a key to see everything that changed for it. Download as Excel.'],
      ['Key', 'Needed: what makes a row the same row in two loads, e.g. ARTICLE_NUMBER or ST_CD. Each key must be in the table only once.'],
      ['Columns', 'All columns of the table are watched. Click one in the form to leave it out. A column added later is watched by itself, from its second load.'],
      ['Changed, New, Gone', '**Changed** = a value differs from the load before. **New** = the row came. **Gone** = the row is not in the load any more.'],
      ['Not a change', 'Capitals only, spaces at the end, and empty against blank.'],
      ['How long', '**Keep N days** (default 365, up to 3650). Older changes are deleted after each load.'],
      ['If it fails', 'The load is kept. The run shows a warning, and the changes of that load are not recorded.'],
      ['Which jobs', 'Full replace only. The first comparison is made on the next load.'],
    ],
  },
  {
    id: 'views', emoji: '❄️', title: 'Creating a view — validate first',
    lead: 'Save stays switched off until the current SQL passes every check. The server checks again before it creates anything.',
    rows: [
      ['Read-only SELECT', 'Only SELECT or WITH, one statement. The module adds CREATE VIEW itself.'],
      ['Compiles', 'Snowflake must accept the query.'],
      ['Columns', 'Names must be unique (ignoring case) — give duplicates an alias. _GD_RUN_ID and _GD_LOADED_AT are reserved.'],
      ['Row count', 'Shown so you know the size before you schedule it.'],
      ['Where', 'Views are always created in **V2RETAIL.ARS_GETDATA** and named **V_GD_…** (added if you leave it out). Nothing else in Snowflake can be changed from here.'],
    ],
  },
  {
    id: 'modes', emoji: '🔁', title: 'Load modes',
    rows: [
      ['Full replace', 'Reloads everything. The new copy is loaded into a side table and swapped in only if its row count matches Snowflake — ARS never reads a half-loaded table, and a failed run leaves yesterday’s data in place.'],
      ['Incremental', 'Reads rows where the watermark column is **≥** the last loaded value and merges them on the key columns. The first run, and **Full reload**, load everything.'],
      ['Append', 'Adds every row of every run — a snapshot history. _GD_LOADED_AT tells the runs apart.'],
    ],
  },
  {
    id: 'onchange', emoji: '⚡', title: 'When the source changes',
    lead: 'Instead of fixed times, a job can run when its Snowflake tables change — but only when it is sensible to.',
    rows: [
      ['Watch these tables', '**Find tables** lists every table behind the source with its last change. Tick only the table(s) whose change should reload the job — a table that changes all day would reload it all day.'],
      ['Check every', 'How often ARS asks Snowflake (default 5 minutes). Asking costs no warehouse time.'],
      ['Wait until quiet', 'Runs only after the tables stop changing for this long (default 10 minutes), so a half-finished upstream reload is never copied. Several changes in a row become one run.'],
      ['Only between', 'The hours (and weekdays) a change may start a run, e.g. 06:00–22:00. A change outside them waits for the window to open.'],
      ['At most once every', 'The minimum gap between runs (default 1 hour).'],
      ['Safety run', 'Optional daily time when the job loads anyway — unless it already loaded in the last 23 hours. Insurance in case a change is missed.'],
      ['Status line', 'Under the trigger in Sync Jobs: up to date, waiting for quiet, waiting for the window, next run allowed at …, or an error (a watched table can’t be read — nothing runs until it is fixed).'],
    ],
  },
  {
    id: 'history', emoji: '🕘', title: 'Reading the run history',
    rows: [
      ['AUTO / MANUAL', 'AUTO = started by the schedule, its retry, a source change (“change · TABLE time”) or a safety run. MANUAL = Run now, with the user’s name.'],
      ['Stop', 'The ■ button on a running job ends the run within seconds and leaves the local table as it was. Turning a job off (power button) only stops future runs.'],
      ['Snowflake rows vs rows loaded', 'They must be equal. If not, the run fails with “Count mismatch” and the table is not changed.'],
      ['Warning: no valid date', 'The run is fine and the rows are loaded, but some DATE values are not a date (for example 14.12.2026 or blank). Pages that read stock by date leave these rows out. Correct them in the source and run the job again.'],
      ['Skipped', 'A scheduled run found the previous run of the same job still going, so it did not start a second one.'],
      ['Retry', 'A failed scheduled run is retried once after the delay set on the job (default 15 minutes).'],
      ['Failure mail', 'When any run fails — scheduled or Run now, or a run that stopped responding — ARS mails the addresses set on **Sync Jobs** (“Mail when a run fails to”), with the job, the reason, the error and when it retries. Buttons in the mail open the run in Run History and the incident in the Failure Tracker. Mail goes out through **Settings → Email** and only while **Enable Notifications** is ticked there; **Send test** checks it. The run’s details in Run History say whether its mail was sent, and to whom or why not.'],
      ['Resolved mail', 'When the job loads successfully again — the retry, the next schedule or someone’s Run now — everyone gets a **RESOLVED** mail: who resumed it and when, how long it was down, how many runs failed and why, and whether the root cause is written yet.'],
      ['Failure Tracker', 'Every failure grouped into **incidents** (the failed runs of a job until it loads again) with the reason, who resumed it and when. Open an incident to write the **root cause**, the **permanent fix**, an owner and the status (To review → Working on it → Fixed permanently, or No action needed). **By reason** shows which causes come back most — fix those for good. Open incidents stay on the list until they are fixed.'],
      ['Loader', '**Bulk copy** is the default and the fast way in; choose **Classic insert** on the job only if bulk copy gives trouble. A bulk job still uses classic when its data can’t go through bulk copy exactly — the run message says why. Both are checked the same way: row count, values per column and number totals must match Snowflake.'],
      ['Column names', 'In the job’s **Columns** section (after Check source) type a new name to **rename** a column in the local table, or untick Load to **skip** it. Full-replace tables get the new names on the next run; incremental and append tables are renamed in place, so no rows are lost. New Snowflake columns load under their own name, and the run says so.'],
      ['Empty result', 'If Snowflake returns **0 rows** for a full-replace job while the local table has data, the run fails and **keeps the data** — an emptied source is usually a mistake upstream. Tick “Allow an empty Snowflake result” on the job if empty is expected.'],
    ],
  },
  {
    id: 'good', emoji: 'ℹ️', title: 'Good to know',
    bullets: [
      'Schedules only fire while the ARS backend is running. A run missed while it was down starts once when it is back.',
      'Snowflake must be switched on in **Settings → Snowflake**.',
      'Deleting a job keeps its local table unless you tick “also drop”.',
    ],
  },
]

export default function GetDataHelpPage() {
  return <HelpPage title="Get Data · Help" tag="Guide" sections={SECTIONS}
    intro="A plain-language guide to Get Data — what it does, how each screen works, and how to read the run history." />
}
