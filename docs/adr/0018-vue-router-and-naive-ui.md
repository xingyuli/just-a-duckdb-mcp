# The Vue app uses Vue Router and Naive UI, and it has no Pinia store

The pages are login, connections, tokens, and waiting scripts. Vue Router switches among them. Each page loads its rows from `/api` when it opens. The cookie is httpOnly, so the browser has no session token to keep in a store, and there is no Pinia. Components come from Naive UI. The submodule is an npm project. Pinia would cache those rows in the browser. Element Plus was the other component library.
