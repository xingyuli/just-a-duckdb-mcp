# Connection and database names are plain identifiers

A connection name and each allowed database must be a letter or underscore, then letters, digits, or underscores. A save that breaks this writes nothing. Qualified names are then `connection.database.table` split on dots. Quoted or hyphenated names would need a real SQL tokenizer for a check that is only a name comparison.
