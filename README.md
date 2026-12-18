# Internship Tracker

A single-user Flask app for tracking internship applications in a browser. Add entries manually or through the local API. The Gmail Inbox displays email metadata forwarded by n8n. Gmail credentials stay in n8n.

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
- `requirements.txt` lists Flask and python-dotenv. Python includes SQLite support.

## Data and backups

Flask creates `instance/tracker.sqlite3` on the first dashboard visit. Each row has a unique ID, company, position, date in YYYY-MM-DD format and status. Records survive restarts. To back up the tracker, stop the server and copy this file somewhere safe. If your project is inside OneDrive, the database may sync with your account. Avoid running multiple copies against a synced database.

The app uses Flask's development server and has no login. Keep it on your own computer.

## Tests

Run the automated tests from the project folder.

```powershell
.\.venv\Scripts\python.exe -m unittest -v
```

On macOS or Linux use `.venv/bin/python -m unittest -v`. The tests in `test_app.py` use temporary databases to check adding, editing, deleting, filtering, totals, invalid submissions, and missing records. They leave your applications untouched.

## Create an application from n8n

The endpoint is `POST /api/applications`. It uses a separate API key and requires no browser login or form token. The existing dashboard works without the key.

### Local configuration

The current installation already has a generated key. For a fresh checkout without a .env file, run this once in PowerShell from the project folder after installing the requirements.

```powershell
.\.venv\Scripts\python.exe -c "import secrets; open('.env', 'x').write('TRACKER_API_KEY=' + secrets.token_hex(32))"
```

Start or restart Flask after changing the key. An existing TRACKER_API_KEY environment variable takes precedence. Keep .env private. Git ignores it, but OneDrive may sync this folder.

### HTTP Request node

1. For n8n running directly on the same computer, connect **Manual Trigger** to **HTTP Request**.
2. Set **Method** to **POST** and **URL** to `http://127.0.0.1:5000/api/applications`.
3. Under **Authentication**, select **Generic Credential Type** and **Header Auth**. Create a credential with **Name** set to `X-API-Key`. For **Value**, copy only the text after `TRACKER_API_KEY=` from .env. Keep the key in the credential, out of the workflow body.
4. Enable **Send Body**, select **JSON** for **Body Content Type**, and choose **Using JSON**. Use this example with your own data.

```json
{
  "company": "Northwind",
  "position": "Data Intern",
  "status": "Applied",
  "application_date": "2026-05-10"
}
```

5. Execute the node and refresh the dashboard. A successful test saves a real record. You can delete it with the trash icon.
6. To automate, switch to **Using Fields Below** and map the previous node's fields using expressions such as `{{ $json.company }}`. Omit the date field entirely to use the Flask computer's current date. For retries across different days, supply a stable date.

Docker and n8n Cloud have separate network environments. Their loopback address does not reach this PC. Keep the local development server private. For a remote setup use a secured deployment with HTTPS and restrict access to the dashboard separately.

### Request and response rules

Company and position each require 1 to 100 characters after trimming. Use exactly Applied, Interview, Offer, or Rejected. Dates must be valid YYYY-MM-DD strings. The API also accepts `applied_on` instead of `application_date`. Provide only one date field. Extra fields are rejected.

| HTTP status | Meaning |
| --- | --- |
| 201 | Created. Returns id, company, position, status and application_date. |
| 400 | Invalid JSON, field, status or date. Read the error field. |
| 401 | Missing or incorrect X-API-Key header. |
| 409 | Same company, position and date already exist. Case and surrounding spaces are ignored. A status change does not create or update a record. Use the dashboard to edit it. |
| 415 | Send a JSON body with Content-Type application/json. |
| 503 | Configure the server key and restart Flask. |

Duplicate prevention applies to API submissions and checks existing dashboard records. Manual entry remains unchanged. The automated tests use a temporary database and a test key.

See the [n8n HTTP Request guide](https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.httprequest/) and [credential guide](https://docs.n8n.io/integrations/builtin/credentials/httprequest/).

## Gmail Inbox

Restart Flask after updating the code. The first database connection creates the email_events table alongside existing applications. No reset or manual migration is needed. The API uses the same TRACKER_API_KEY as the application endpoint.

### Forward messages from n8n

1. Set up a [Gmail Trigger](https://docs.n8n.io/integrations/builtin/trigger-nodes/n8n-nodes-base.gmailtrigger/) in n8n for relevant incoming messages. Inspect a sample message to find its ID, sender and subject.
2. Use Applied, Interview, Offer or Rejected for clear suggestions. For relevant emails with an uncertain outcome, send `"status": "Needs review"`. Skip unrelated messages.
3. Add an HTTP Request node. For n8n running directly on this PC, use POST to `http://127.0.0.1:5000/api/email-events`. Reuse the **Header Auth** credential with the header name `X-API-Key`. The same networking restrictions described above apply.
4. Enable **Send Body**, choose **JSON** and map exactly four fields using **Using Fields Below**. Use Gmail's individual message ID for message_id. A thread ID would group separate replies together. Set sender to the From text, subject to the subject line and status to the suggested status. Send strings only.
5. To try it manually, use **Using JSON** with the following example. A successful request creates a persistent inbox entry.

```json
{
  "message_id": "example-gmail-message-001",
  "sender": "Northwind Recruiting <jobs@example.org>",
  "subject": "Interview invitation for Data Intern",
  "status": "Interview"
}
```

The four fields must be nonempty single-line strings. The limits are 512 characters each for message_id and sender and 1,000 for subject. IDs are case sensitive after trimming outer whitespace. Omit the email body, attachments and all other fields.

Use the same message_id for every delivery of one email. Both 201 and 200 mean success in n8n. Each response includes the same local id and message_id for that email.

| Delivery | HTTP | review | Effect |
| --- | --- | --- | --- |
| First delivery | 201 | pending | Adds one inbox entry. |
| Retry before review | 200 | pending | Updates only the suggested status if it changed. Keeps the original sender and subject. |
| Retry after review | 200 | reviewed | Leaves the email and application unchanged. |

All deliveries require a valid key and the four valid fields. If the suggestion changes while the review dialog is open, refresh and review the latest suggestion before applying it.

### Review suggestions

- Click **Refresh** in Gmail Inbox to see messages already forwarded to Flask. Refreshing does not contact Gmail.
- Click **Review** and select an existing application by company, role, date and ID. All applications are available even when the table is filtered. You can also choose **Create new application**, even when the list is empty.
- Enter the company, position and actual application date. The date starts blank. Confirm the suggested status or choose a valid status for **Needs review**, then click **Create application**. This saves the new application and marks the email reviewed together. If the company, position and date match an existing record, select that record instead. A failed submission leaves the email pending.
- For **Needs review**, choose an application and explicitly select Applied, Interview, Offer or Rejected. The inbox records your chosen status on approval. Only the email endpoint accepts Needs review.
- Compare the current and suggested statuses. **Cancel** leaves the email pending. **Apply status** changes only the selected application's status and marks the email as applied in one database transaction. The dashboard returns to the full list.
- Each suggestion can be applied once. If another tab changed the application, refresh and review again. Use the application editor to correct a status afterward.

Inbox history includes the sender, subject, message ID, suggested status and the name of the application when reviewed. Deleting an application keeps this history. Keep database copies private, including OneDrive backups. The local dashboard has no login.

The unittest suite also checks email authentication, validation, duplicate IDs, safe display of email text, and protection against stale or repeated reviews.
