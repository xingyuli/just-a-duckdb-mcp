# A project is one directory

A project is one directory a person records so a token can name it. The catalog assigns a 6-character id of lowercase letters and digits. The path is a reminder for that person: the catalog trims whitespace, requires a leading `/`, and stores the rest unchanged. It does not expand `~`, resolve symlinks, or stat the path. The same trimmed path cannot be saved twice. The path can be edited later, and the project id stays. Two checkouts of one product are two projects. The catalog has no person accounts.

A token names a caller. A general token names no project. A project token names one project. Both call the same tools on the same saved connections. A limit by project waits for a later design.

The nav is Connections, Projects, Tokens, Scripts, Routes. Projects are added on their own page. That table shows the id, the path, and how many tokens name the project, including revoked tokens. The path is edited on that row. Delete is unavailable while the count is not zero. A new token selects an existing project. The Tokens table shows the project id. The path is shown on demand and in the project picker.
