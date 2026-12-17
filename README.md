# Internship Tracker

A single-user Flask app for tracking internship applications in a browser. All entries are manual. There is no Gmail connection or account setup.

## Run on Windows

Install Python 3.10 or newer. Open PowerShell in the project folder. For a fresh installation, run

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Start the app with this command each time you want to use it.

```powershell
.\.venv\Scripts\python.exe app.py
```

Open [http://127.0.0.1:5000](http://127.0.0.1:5000) and keep PowerShell open. Press Ctrl+C to stop the server. Refresh any open dashboard tabs after restarting because the form token changes.

## Run on macOS or Linux

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python app.py
```

Use the same browser address. Only the last command is needed on subsequent runs.

## Use the tracker

1. Click **Add application**. Enter the company and position, check the date, and choose Applied, Interview, Offer, or Rejected.
2. Click **Save application**. The newest application dates appear first.
3. Select a status card or use the dropdown to narrow the list. The cards always count all records. Choose **Total applications** to clear the filter.
4. Click the pencil to edit a record. Saving returns you to the full list.
5. Click the trash icon and confirm to permanently delete one application.

## How it works

- `app.py` runs the Flask server. A GET request for the dashboard counts records by status and fetches the rows matching the filter. Flask passes these results to the HTML template.
- `templates/dashboard.html` uses Jinja loops to turn the counts and rows into cards and a table. One dialog handles both adding and editing.
- `static/style.css` provides the dark theme and switches table rows to a stacked layout on smaller screens.
- `static/app.js` opens the dialog, fills in existing values when editing, confirms deletion and changes the status query in the URL. Keep JavaScript enabled.
- Forms send POST requests to the add, edit and delete routes. Flask checks the session token and validates submitted fields. SQL placeholders keep user input separate from SQL commands. SQLite saves the changes and Flask redirects to the dashboard.
- `requirements.txt` lists Flask. Python includes SQLite support.

## Data and backups

Flask creates `instance/tracker.sqlite3` on the first dashboard visit. Each row has a unique ID, company, position, date in YYYY-MM-DD format and status. Records survive restarts. To back up the tracker, stop the server and copy this file somewhere safe. If your project is inside OneDrive, the database may sync with your account. Avoid running multiple copies against a synced database.

The app uses Flask's development server and has no login. Keep it on your own computer.

## Tests

Run the automated tests from the project folder.

```powershell
.\.venv\Scripts\python.exe -m unittest -v
```

On macOS or Linux use `.venv/bin/python -m unittest -v`. The tests in `test_app.py` use temporary databases to check adding, editing, deleting, filtering, totals, invalid submissions, and missing records. They leave your applications untouched.
