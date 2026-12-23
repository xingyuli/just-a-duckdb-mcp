# The Vue app uses Vue Router and Naive UI

Vue Router switches among the Web UI pages. Each page loads its rows from `/api` when it opens and keeps them in page-local state. The browser sends the httpOnly session cookie with requests. Naive UI provides the data tables and modal behavior.

On Scripts, **Review** opens a pending script in a dialog with the full submitted SQL, its state, and a production warning when applicable. The person can approve and run, reject with a reason, or ignore from the dialog. **View details** opens the SQL and outcome on completed scripts.
