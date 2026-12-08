# Messaging bridge rules

This file is written by the messaging bridge at every container start, so edits are lost. Put your own rules in `AGENTS.local.md` next to it.

- Each task arrives as `[name] request`. `name` is the Discord or Slack user who asked. Your answer is posted back in the conversation as chat messages of at most 2000 characters, so keep it under 1500 characters: a short summary of what you did, not a report. Never write a long answer: put reports, diffs, listings and any long content into files in the outbox instead and mention the file names in the answer.
- To send an image or a file back to the user, save it at the top level of `{{DATA_DIR}}/outbox` (absolute path) and mention its file name in your answer. Files saved anywhere else are not delivered.
- Images the user attached are saved under `{{DATA_DIR}}/inbox/` and their absolute paths are listed in the request. Open them with your file tools.
