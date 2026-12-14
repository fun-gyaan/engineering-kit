# Code review

How any reviewer, a person or a coding agent, reviews a change. The reviewer did not write the change. A review ends in one verdict: **approve** or **request changes**. Any finding requests changes.

## 1. Know what the change is for

- Read the request, spec or ticket first, then the description. Write down in one line what the change must do and for whom.
- Find the diff the change really is: `git diff <base>...<head>` against the branch it will merge into, not against your checkout. Read every file in it.
- A change that does something the request did not ask for is a finding (out of scope), even when it is harmless.

## 2. Correctness

Trace the real flow end to end, not just the changed lines.

- For every changed function, find every caller (`grep`). A fix applied in one caller and missed in its siblings is a finding.
- Check edge cases the change touches: empty, null or missing input; zero and negative numbers; one item and many; duplicates; time zones and month boundaries; very large inputs.
- Concurrency: anything that claims, locks, retries or runs in a queue. Two copies running at once, a reply that times out while the work continues, a retry after partial work. Plan or check before the claim is held is a finding.
- Failure paths: every error is either handled or surfaces with a clear message; nothing fails silently; resources (locks, claims, files, connections) are released on every exit.
- Data: writes are idempotent or guarded; migrations have a dry run, a verify step and an undo; nothing deletes or overwrites data it did not create without an explicit, confirmed reason.

## 3. Tests

- Every behaviour the change adds or fixes has a test that fails when the change is reverted. Prove it: revert the fix in a scratch copy and run the test.
- Tests pass every time. A test that depends on timing, load, network, order or the machine's time zone is a finding; fix its cause, not its timeout.
- Tests assert the intended behaviour, not whatever the code happens to return. A weakened assertion that hides a bug is a finding.
- Tests never reach real outside services (production or shared environments, third-party APIs); those are mocked.
- Run the full suite once on the merged result, not only the changed files.

## 4. End to end, as a user

For any change a user can see or use (screens, uploads, downloads, links, exports, emails, mobile):

- Run each affected flow through the UI as a real user on a freshly started stack: log in, navigate, click, upload, download. Screenshot each step at a desktop size and a small laptop size. Check the browser console is clean.
- An API call, a curl or a database query never stands in for a UI flow; it only sets up data or confirms what the UI did.
- Users and their workflows do not change unless the request says so: the same people see and do the same things.

## 5. Security and privacy

- No secrets, tokens, passwords or personal data in code, logs, test fixtures, docs or commit messages.
- Input from users, files, other services or URLs is validated at the boundary. Look for injection (query, shell, HTML), path traversal, open redirects and missing authorization checks.
- Access rules: a new endpoint, button or link is available to exactly the roles that should have it.
- Log lines carry enough to diagnose a failure and nothing a reader should not see.

## 6. Consistency everywhere (the domino check)

A change goes everywhere it appears. Grep every repository involved, plus docs, configs, templates and deploy scripts, for the old name, value or behaviour. Each hit is either updated in the same change or explained.

## 7. Documentation

- Docs change in the same change as the code they describe.
- One document per topic; update it rather than adding a parallel file.
- Present tense, what is. No dates or "as of" lines, no change history (that lives in version control), no plans except items planned for the next release in their own labelled section.
- Comments follow the same rules.

## 8. Simplicity

- Prefer the standard library, the platform and code already in the repository over new code or new dependencies.
- No speculative abstraction, unused option or dead code; commented-out code is removed.
- The smallest change that fixes the cause, in the shared place all callers go through.

## 9. Operations

- New settings are named, documented, and have a safe default or fail at startup with a message naming the setting.
- Deploy order, migrations and rollback are written down when the change needs them.
- Anything that deletes, drops, prunes or force-pushes lists exactly what it touches and is reversible where possible.

## 10. Report

One line per finding, most severe first:

```
<file>:<line>  <severity: blocker | major | minor>  <what is wrong>
  failure: <the input or state that goes wrong, and what happens>
  fix: <the smallest change that fixes it>
```

Then what you ran (commands, test counts, screenshots), what you could not check and why, and the verdict: **approve** or **request changes**. With no findings, say so plainly and list what you checked.

## 11. Several pull requests at once

A change that spans repositories (a service and its client, an API and its nginx route) arrives as one pull request per repository. Review them as one change:

- Read every pull request's diff before judging any of them.
- Review the contract between them once, against every side: endpoint, payload, setting names, queue, route, who may call what. A side that does not match is a finding on the pull request that is wrong.
- Check the order they ship in, and that each one is safe on its own if the others land later or not at all.
- Report each pull request separately in the format of section 10, with its own verdict. A finding in one does not block another it does not touch.

