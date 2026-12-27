// The sample-team stack for a Python script: the same one a ui script gets from withUiStack({ sampleTeam: true })
// (platform sign-in, the fake model, the fake bank, mail, a workflow worker and the team scripts/sample_team.py
// installs). Prints `READY <json>` with each service's port and the people's password, then keeps the stack up until its
// stdin closes. docs/usecases/lib/recipe_stack.py starts it and hands an Example folder what it needs to sign in.
import {
  AGENTS_PORT, DOCUMENTS_PORT, FILES_PORT, KB_PORT, PLATFORM_PORT, TOOLS_PORT, withUiStack,
} from '@ops-ai/usecase-runner/harness';

// The seed's password, which withUiStack hands the installer for the team's people.
const PASSWORD = 'northfield-demo';

await withUiStack(
  async () => {
    const ports = { platform: PLATFORM_PORT, agents: AGENTS_PORT, tools: TOOLS_PORT, kb: KB_PORT, files: FILES_PORT, documents: DOCUMENTS_PORT };
    console.log(`READY ${JSON.stringify({ ports, password: PASSWORD })}`);
    await new Promise((done) => {
      process.stdin.on('end', done).on('close', done).resume();
    });
  },
  { sampleTeam: true },
);
// A worker's or a server's open handle must not keep the process alive after the stack has stopped.
process.exit(process.exitCode ?? 0);
