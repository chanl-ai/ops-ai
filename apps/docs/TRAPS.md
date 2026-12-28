# Known traps: apps/docs

- The preview build fails with "fatal: bad object" from `ignoreCommand` after a merge of develop => Vercel's shallow clone lacks `VERCEL_GIT_PREVIOUS_SHA`, so `git diff` exits 128 and Vercel counts that as a failure; `vercel.json` turns every non-zero exit of the diff into 1 (build), and only a clean diff skips.
