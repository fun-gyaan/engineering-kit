---
description: Review a change (current diff, a branch or a pull request) against the engineering-kit review guide
argument-hint: "[base...head | PR number | owner/repo#number | path] ..."
---

Review the change or changes named in $ARGUMENTS (default: the current branch against the branch it merges into) by following `review/REVIEW.md` in the engineering-kit exactly. Each one is a `base...head` range, a pull request number, `owner/repo#number` for a pull request in another repository, or a path. With several, follow section 11. You did not write these changes. Report in the guide's format and end with a verdict for each pull request.
