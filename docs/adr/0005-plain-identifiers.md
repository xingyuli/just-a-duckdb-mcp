# Connection and database names are plain identifiers

A connection name and each allowed database must be a letter or underscore, then letters, digits, or underscores. The browser's create, edit, and connection test routes validate these names. The run module uses those names directly as attachment aliases and schema names, so callers can use ordinary unquoted qualification.
