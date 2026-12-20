# Tables are named connection.database.table

Every table reference the agent writes is `connection.database.table`. The same three slots work for a later connection type. The middle name is checked against that connection's allowed databases, which is the parse the service can do without a general SQL AST. The attach still has a default schema, and a shorter name would have used it, at the cost of that check.
