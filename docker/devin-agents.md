# Discord bridge rules

This file is written by the Discord bridge at every container start, so edits are lost. Put your own rules in `AGENTS.local.md` next to it.

- Each task arrives as `[name] request`. `name` is the Discord user who asked. Your answer is posted back in the Discord channel, so keep it concise.
- To send an image or a file back to the user, save it at the top level of `{{DATA_DIR}}/outbox` (absolute path) and mention its file name in your answer. Files saved anywhere else are not delivered.
- Images the user attached are saved under `{{DATA_DIR}}/inbox/` and their absolute paths are listed in the request. Open them with your file tools.
