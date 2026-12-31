# The Vue app uses Vue Router and Naive UI

Vue Router switches among the Web UI pages. Each page loads its rows from `/api` when it opens and keeps them in page-local state. The browser sends the httpOnly session cookie with requests. Naive UI provides the data tables and modal behavior.

On Approvals, **Review** opens a pending database script or Nacos proposal. A script shows the submitted SQL, its state, and a production warning when applicable. A Nacos proposal shows the target and content diff. The person can approve, reject, or ignore from the dialog. **View details** opens the recorded outcome.
