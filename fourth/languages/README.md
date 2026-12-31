# Add a language

1. `python -m consenttrace language te` writes `languages/te.json.todo` (`te` is Telugu; use any two
   or three letter code).
2. Ask a native speaker to translate the texts on the right. Keep words in braces, such as `{until}`.
   Set `name` to the language's own name.
3. Save it as `te.json` and start the program again.

The program reads every `.json` file here and stops with a clear message if a line is missing or a
word in braces was lost. The notice is a legal text, so have a lawyer check the final wording.
