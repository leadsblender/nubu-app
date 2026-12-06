# The file a person's own Hermes gets when they connect the app

`nubu-app.md` is a template. At the moment someone connects the Nubu app to their own Hermes, the
words in double braces are filled in for that person and the result is handed to their agent, so it
knows what the app is and how to work with them in it. It names no person: everything about them comes in
through the fields.

`link.fill_brief` fills it in; the plugin sets the result as the channel prompt of every turn from the
app (`adapter.py`). Every field is cut to one plain line before it goes in.

The fields: name, connected_on, language, timezone, guide_name, guide_line (one sentence on who that
guide is), program_line (where they are in their Foundation Week), remind_am, remind_pm.
