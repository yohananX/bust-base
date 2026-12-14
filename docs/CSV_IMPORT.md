# CSV imports

School administrators can import **classes, subjects, students, and staff** at
**System → Import** (`/school-admin/import/`). A preview checks the file without
saving records; confirmation performs the import.

## Upload and review

1. Download the template for your import type. Replace the example rows with
   your data, keeping the headers.
2. Export the spreadsheet as **CSV UTF-8**. Use `YYYY-MM-DD` for dates and keep
   phone numbers as text so leading zeroes are preserved.
3. Select the import type and upload the file. For subjects, select the academic
   session as described below.
4. Choose **Preview import**. Review the ready, existing, and error counts. The
   table shows the first ten rows; validation checks every row. Error row numbers
   start at the first data row, not the header.
5. Correct flagged rows and preview again, or confirm an import that has ready
   rows. Existing records are skipped rather than updated. Check the final counts
   and row errors after confirmation.

Completed imports appear in **Import history**, including the filename, counts,
date, and administrator. Preview counts are estimates: duplicates in the same file
or records added while you review can change the final counts.

If a request fails while confirming, reload import history before retrying—the
server may have saved the records even if the response did not reach the browser.

## Subjects: select the session once

The subject template now uses:

```csv
class_name,subject_name,pass_mark
Primary 1,English Studies,40
Primary 1,Mathematics,40
```

Choose **Subjects**, then choose **Academic session** on the page. The school's
current session is visibly preselected. If no session is current, select one
explicitly; the page does not guess another year.

- Omitted or blank `session_name` cells use the selected session.
- Older CSVs can keep `session_name`. A filled value overrides the page selection
  for that row, and must name a session belonging to your school.
- **Use session_name from CSV** requires an explicit session name on each row.
- `class_name` must match an existing class, and that class must have a
  **class offering in the target session**. Imports do not create subject class
  offerings. Set them up under **Sessions & Terms** before importing.
- `pass_mark` is optional; leaving it blank uses the subject's default.

For mixed-session files, add `session_name` to the header:

```csv
class_name,session_name,subject_name,pass_mark
Primary 1,2025/2026,English Studies,40
Primary 1,,Mathematics,40
```

The blank cell uses the session selected on the page. Preview and confirmation
use the same selection even if a different session becomes current meanwhile.
If the selected session becomes unavailable, upload and preview again.

## Other import types

| Type | Required columns | Preparation |
|---|---|---|
| Classes | `name` | `section` links an existing academic stage. Blank or unknown stages use the **Unclassified** fallback. |
| Students | `first_name`, `last_name` | Any supplied class names must already exist. Guardian details are optional and can be added later. |
| Staff | `first_name`, `last_name` | Use `TEACHER` or `ADMIN` for `role`; a blank role defaults to `TEACHER`. |

The student download includes `username`, numbered `guardian_1_*` and
`guardian_2_*` columns, and a `guardians` column. Use numbered columns **or** the
delimited `Name|email|phone|REL;Name|…` format. Legacy `parent_*` columns remain
supported. Leave guardian fields blank when the information is unavailable.

## File errors

The upload rejects empty files, unreadable UTF-8, missing required headers,
duplicate or unnamed headers, malformed quoting, and rows with more values than
headers. Correct the file and preview again. A failed replacement upload clears
the previous staged preview; no records are imported by validation.

Uploads and confirmation also work as ordinary full-page submissions without
JavaScript. The enhanced page adds inline updates, loading states, and keyboard
focus on the resulting preview or errors.

## Command-line alternative

The existing management command accepts one subject-session default too:

```powershell
python manage.py import_data --type subjects --file subjects.csv --school SCHOOL_CODE --session "2026/2027" --dry-run
```

Replace the filename, school code, and session name with your own values. Review
the dry-run output before removing `--dry-run` to save records. Filled row-level
`session_name` values override `--session`, just as in the web flow.

The download definitions in `data_import/importers.py:TEMPLATES` are the source
of truth. Previously downloaded files and `data_import/samples/` are not rewritten;
download fresh templates from the page when needed.

Developer checks: `python manage.py test data_import` and `python manage.py check`.
