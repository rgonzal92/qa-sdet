# The plugin-log digest keeps only words known to be safe

The anonymized digest shows a command's words only when they are known to be safe (a tool, verb, flag, path shape, number or the plugin's own word); every other word becomes an alias and quoted text is redacted. The earlier mask hid the shapes it knew, and "every block-list of shapes missed the next shape" (a typed value, a `hasText` filter, a bug's symptom, search words, a page's name) (26d1211; `lib/qa_sdet/digest.py`). A new leak is fixed by extending the keep-list, never by adding a block-list pattern.
