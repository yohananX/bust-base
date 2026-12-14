# Assignment workspace

## Purpose

Administrators configure classes, subjects, sessions, and staff teaching
assignments; teachers find their assigned class–subject combinations and enter
scores. Success means an administrator can configure a whole class efficiently,
and a teacher can find the right subject in the right class without scanning a
long list.

Assignments belong to one teacher and one session-specific class–subject
configuration. The teacher portal uses the school's current term and its
academic session. One teacher may teach many subjects across many classes.

## Scope

Redesign administrator assignment management and the teacher dashboard / My Assignments page. Preserve the existing Grace House design tokens, authentication, session-specific class configurations, and scoring behavior. No migrations, database setup changes, outbound notifications, or changes to CSV import.

## Administrator workflow

1. Search for and select a teacher.
2. Open an explicit class offering (class + academic session), or choose one from the teacher's compact class overview.
3. **Assign all subjects** adds every configured subject in that offering, skipping existing assignments.
4. **Assign selected** remains available for individual subjects.
5. **Remove all** opens an inline confirmation naming the teacher, class, session, and assignment count. Confirming removes only that teacher's assignments in that offering.
6. Individual removal remains available. Subjects, class configurations, other teachers' assignments, and scores are never removed by these actions.

All mutations are CSRF-protected, administrator-only POSTs. Validate the entire selection before writing, use a transaction, and retain the selected teacher/class after an action. Ordinary forms work without HTMX; enhanced requests refresh the workspace and counts together.

## Teacher workflow

- The default dashboard shows a compact class overview (six classes per page) when a teacher handles multiple classes. A single-class teacher goes directly to their subjects.
- Choosing a class opens its subject assignments (eight per page), each with scoring progress and a direct Enter scores link.
- Search matches class names, subject names, and subject codes, including combined searches such as `Mathematics JSS1`.
- Class and scoring-state filters work together with search. States distinguish incomplete scoring, fully scored assignments, and classes without enrolled students.
- Clear filters, paging, and browser back/forward retain a useful URL. Search and filters work without JavaScript.
- Workload totals and completion feedback describe the whole current-term workload, not only the filtered page.
- The separate My Assignments page shares the same browsing behavior.

## Technical decision

Keep this in the existing Django monolith. Use tenant-scoped Django forms for administrative inputs; keep bulk mutations in the existing assignment views. A focused read-only `academics/assignment_dashboard.py` module builds progress and browser context for both teacher routes. Fetch enrollments and scores once per workload rather than once per assignment.

Alternatives: client-only filtering still downloads every assignment and has no non-JavaScript path; a new API/frontend framework adds unnecessary dependencies; merely adding select-all checkboxes leaves the long dashboard unchanged.

## Failure and safety behavior

- Malformed, cross-school, cross-offering, or wrong-role inputs do not partially change assignments.
- Repeating assign-all creates no duplicates; repeating a confirmed clear is harmless.
- A missing confirmation prevents bulk removal.
- Invalid teacher filters fail closed and offer a way back to valid assignments.
- Empty classes never masquerade as fully graded.
- HTMX validation and transport errors are visible; failed requests do not pretend to succeed.

## Direction contract

**THESIS:** A class-first teaching workspace replaces the unbounded assignment wall. Find the class, then the subject; search remains a shortcut across both.

**OWN-WORLD:** Preserve the established gold / ink / paper identity, Public Sans controls, semantic scoring colors, restrained panel borders, and familiar form controls. Shared navigation and tokens stay untouched.

**STORY:** Administrators see exactly whose assignments they are changing and in which session. Teachers see where their workload lives and can jump straight to its score grid.

**FIRST VIEWPORT:** Existing navigation frames a short greeting and current-term context. A labeled search/class/status toolbar sits above six compact class summaries. Administrator management places teacher selection beside a class selector and class-scoped bulk actions before any subject list.

**FORM:** Class-first index with a focused, paginated subject workspace; candidate 5. `seed:ff87711dff637206`. The user asked to continue after declining the workflow question; class-first is the documented implementation assumption, not a claimed visual approval.

**FINISH:** The build is complete when the verification below covers the
behaviour and the implementation matches the established visual system.

The work extends the existing visual system rather than replacing it; compare final styles with `school/static/css/tokens.css` and `templates/base.html`. No shipping raster assets are introduced.

## Verification

Integration tests cover bulk-action scoping, confirmation, idempotency, all-or-nothing input validation, ordinary/HTMX responses, teacher search/filter combinations, bounded pages, term isolation, progress, and query growth. Browser checks use synthetic data in an isolated database, never the school's populated database.

Synthetic browser verification confirmed the teacher dashboard's class overview, workload summary, and search/filter layout at desktop and 390 px mobile widths, with no horizontal overflow. It also confirmed the administrator teacher/class selection, selected-class subject list, bulk remove confirmation, cancel flow, and mobile overflow behavior. The remove-all confirmation uses in-flow layout so it cannot cover the surrounding class status or controls.
