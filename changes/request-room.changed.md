A chat with a limit per call (`models.limits`) keeps working however much it looks up: repeated entries are sent once, long
results keep whole entries with their sources, and the oldest look-ups become one line. Before the room runs out the
assistant answers from what it found and says what is missing. Actions already carried out are never asked for again.
