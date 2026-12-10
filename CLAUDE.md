# Notes for Claude

## Tasks that need Stephanie (Notion)

`TODO.md` is this project's backlog. When work here hits something only Stephanie can do (a login, API key or secret, account or billing setting, decision, approval, contacting someone, a step on her phone or computer), don't only ask in chat. Put it in Notion:

1. **Project.** In BPT Projects (`collection://27d978aa-a73a-8003-8eec-000b16958326`), find the project named exactly `adsarchiver`. If there isn't one, create it (Status: In progress). Each repo gets its project the first time it has a needs-Stephanie task.
2. **Check for duplicates.** Look for an open task with Task type `Claude asked` on that project that already covers it; update that one instead of adding another.
3. **Task.** Otherwise add a row to BPT Tasks (`collection://270978aa-a73a-8058-890a-000bbff7b1fd`):
   - Name: the action, starting with a verb
   - Task type: `Claude asked`
   - Project: the `adsarchiver` project
   - Assignee: Stephanie (`user://82db119b-da1b-49be-bad9-a2b47202bf60`)
   - Status: Not started
   - Link: where it came from (the `TODO.md` line on GitHub, a PR, an issue or the session URL)
   - Description/Remarks: why Claude can't do it, and the exact steps
   - Priority and Deadline: only when known, e.g. it blocks a launch date
4. **Tell Stephanie** in chat, with the Notion link. When she says it's done, set Status to Done.

She sees these in the **Claude asked** view of BPT Tasks.
