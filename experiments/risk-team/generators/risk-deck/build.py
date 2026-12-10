"""Writes the AI risk deck's slides into deck/project from the text below.

The screen recordings are not kept in the repository, so each media slot is a placeholder until they are
re-recorded from pages/screens.
Run: python3 build.py; it rewrites pages/deck/project.
"""
import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2] / "pages" / "deck" / "project"
SLIDES = ROOT / "slides"



def media(name, still_only=False, cls="shot"):
    return f'<div class="{cls}"><span class="ph">Recording not included: re-record from the screens</span></div>'


def write(sid, html):
    (SLIDES / f"{sid}.html").write_text(html.strip() + "\n")


def clip(sid, title, name, caption, notes, real=False):
    """One recording, one sentence above it, one short line below it. Everything else goes in the notes."""
    tag = '<span class="real">Ops AI today</span>' if real else ''
    add(sid)
    write(sid, f"""
<section id="{sid}" class="clip" data-transition="fade">
<h2>{title}</h2>
{media(name)}
<p class="clipcap">{tag}{caption}</p>
<aside>{notes}</aside>
</section>""")


def say(sid, title, line, notes, cls="alt"):
    """A slide that makes one statement."""
    add(sid)
    write(sid, f"""
<section id="{sid}" class="say {cls}" data-transition="fade">
<h2>{title}</h2>
<p class="line">{line}</p>
<aside>{notes}</aside>
</section>""")


def stat(sid, number, line, source, notes):
    add(sid)
    write(sid, f"""
<section id="{sid}" class="accent withfoot" data-transition="fade">
<p class="big">{number}</p>
<p class="statement">{line}</p>
<p class="foot">{source}</p>
<aside>{notes}</aside>
</section>""")


ORDER = []


def add(sid):
    ORDER.append(sid)
    return sid


# ── Why ────────────────────────────────────────────────────────────────────────────────────────────────────────────
add("cover")
write("cover", """
<section id="cover" class="dark" data-transition="fade">
<div class="brandbar"></div>
<h1>Risk assessments<br>in Ops AI</h1>
<p class="subtitle">How the second line could review AI-drafted assessments, shown on Helix.</p>
<div class="spacer"></div>
<p class="meta">AI Accelerator · Working draft · 1 December 2026</p>
<aside>This is a working draft for the second-line AI risk team. Every product screen is a design concept with made-up data, except two clips near the end, which are recorded from Ops AI as it runs today. We'd like the team to challenge the method, the screens and the pilot.</aside>
</section>""")

stat("pace", "8%", "of large banks have full controls for their AI agents. 73% already run agents in production.",
     "BCG survey of 26 systemically important banks, November 2026",
     "BCG asked 26 of the largest banks about AI agents. Nearly three in four run them in production. Only two of the 26 say they have full controls for them. The number of assessments is rising faster than the teams who write and review them.")

add("documents")
write("documents", """
<section id="documents" class="say alt" data-transition="fade">
<h2>Every project needs three assessments. AI projects need five.</h2>
<div class="tiles5">
<div class="t">CRA<small>Control risk</small></div><div class="t">TPRA<small>Third party</small></div><div class="t">PIA<small>Privacy</small></div>
<div class="t ai">MRA<small>Model risk</small></div><div class="t ai">AIA<small>AI impact</small></div>
</div>
<aside>Every project gets a control risk assessment, a third-party risk assessment and a privacy impact assessment. If the project uses AI, it adds a model risk assessment and an AI impact assessment. Each one is written by hand today, from documents the project already has.</aside>
</section>""")

say("repeat", "Many of the questions are the same in each one.",
    "Per project today: [X] weeks to approval · [Y] questions · about [Z]% asked more than once",
    "Which vendor, what data, who owns it. The same facts are asked for again in each document, and copied in by hand. [Fill in our own numbers before this goes out.]")

stat("benchmark", "2 weeks → 2 hours", "Standard Bank Group's drafting time for a GenAI risk report. Reviewers still check every answer.",
     "AWS Machine Learning Blog, case study published with Standard Bank Group, November 2026",
     "Standard Bank automated the evidence gathering and first draft behind its GenAI approvals. Drafting went from about two weeks to about two hours. That's drafting time only, from a vendor's blog. Reviewers still check every answer and the committee still decides.")

add("helix")
write("helix", """
<section id="helix" class="say" data-transition="fade">
<h2>We'll use Helix as the example on every screen.</h2>
<div class="example wide">
<h3>Helix virtual assistant</h3>
<ul><li>Answers consumer digital banking questions</li><li>Runs on a vendor's agent platform</li><li>Reads customer profile and card status</li><li>Hands hard requests to Customer Service</li></ul>
<p class="closer">1,047 documents of evidence in Jira, Confluence and uploads</p>
</div>
<aside>Helix is a made-up project. It needs all five assessments, it has a vendor in the middle, and it has a large pile of evidence. The data on the screens is made up, but the shape of the problem is Helix's.</aside>
</section>""")

say("idea", "Ops AI writes the first draft. The second line still decides.",
    "Every claim links to its source, and nothing is approved by the tool.",
    "Here's the whole idea in one line. Ops AI reads the project's documents and drafts each assessment, citing where every claim comes from. Our reviewers check every row and make every decision. The next sixteen slides walk through it on Helix, one screen at a time.", cls="dark")

# ── The screens, one per slide ─────────────────────────────────────────────────────────────────────────────────────
clip("s-portfolio", "Every project and its residual risk, on one page.", "portfolio",
     "Residual risk across all 64 projects, with AI projects marked.",
     "This is the starting page for the second line. Every project with an assessment is here, AI or not. Projects that use AI carry a small AI badge. Risk is residual, after tested controls. From here we open Helix.")
clip("s-inventory", "When a vendor switches on AI, the assessment reopens.", "inventory",
     "Salesforce turned on AI reply drafting. Its TPRA reopens.",
     "The AI inventory lists our own agents and models, and the AI features inside vendor products. Here Salesforce has switched on AI reply drafting. The approved third-party assessment didn't cover that, so it reopens for the reviewer.")
clip("s-hub", "Ask a policy question and get the clause back.", "hub",
     "Each line cites the policy, section and page.",
     "Owners and reviewers ask our policies a question in plain words. Each line of the answer points to the clause it came from. Policies and the L2 taxonomy are marked as the authoritative sources.")
clip("s-policies", "When a policy changes, we see which assessments it touches.", "policies",
     "Annual reassessment flags 14 open rows across 4 projects.",
     "Policy owners still write and approve policies. Ops AI links each clause to the rubric lines it feeds. When the third-party policy moves from every two years to every year, we see the 14 open rows written against the old text, and their owners are asked to review.")
clip("s-templates", "Assessment types are built from our past assessments.", "templates",
     "The CRA type was built from 14 past CRAs, with 3 held out.",
     "We don't design a new template from scratch. The questions, scales, bands and columns are drawn from completed assessments of that type. Three are kept aside to test it later. Nothing is used until Operational Risk and the second line approve it. The appendix shows the setup in more detail.")
clip("s-workbench", "Helix's evidence is read once, before drafting starts.", "workbench",
     "1,047 documents from six sources. Two gaps became questions.",
     "Documents come in from Jira, Confluence, GitHub, SharePoint, uploads and the Teams channel. Coverage shows how much of each assessment the evidence can support, so gaps show up before anyone drafts. Missing evidence becomes a question, and an out-of-date design is flagged.")
clip("s-chat", "Project chat answers from Helix's documents, or says it can't.", "chat",
     "The second question has no answer in the evidence, so it says so.",
     "Chat only reads this project's documents and never writes into the assessment. The first answer cites a Jira story. The second question, how long the vendor keeps transcripts, isn't answered anywhere, so it says that and offers to ask Kofi Mensah, the vendor manager.")
clip("s-scope", "Facts confirmed once answer questions in every document.", "scope",
     "41 shared facts answer 412 of 498 questions across 26 documents.",
     "Owner, data used, vendor, hosting, users and model use are asked for in almost every document. The project owner confirms each fact once, and every document that asks reuses it. If a fact changes, the owner is asked to reconfirm, and the documents that used it are flagged.")
clip("s-people", "Missing evidence becomes a question to a named person.", "people",
     "The answer comes back from Teams and is saved as evidence.",
     "The architecture design says no third party is involved. The statement of work names Sierra. Ops AI spots the conflict and asks the architect in the project's Teams channel. Her reply is saved as evidence, the draft is updated, and the old design is flagged as out of date.")
clip("s-draft", "Each risk is drafted with its sources, and conflicts are flagged.", "draft",
     "The owner accepts, rewrites or regenerates each risk.",
     "This is the main screen. Left: the CRA questions and their state. Middle: the draft for third-party risk, written as separate risks in our usual form, risk of, due to, resulting in. Right: the evidence. The fourth risk has no supporting evidence, so when the owner accepts, it is left out and becomes a question instead.")
clip("s-judge", "Residual risk is rated only after each control is tested.", "judge",
     "Two of three controls have evidence. The outage drill becomes a new mitigation.",
     "The rating follows our rubric, and the reason is written down. Likelihood three times impact four is 12, High. Then each control is checked against its expected objective. The outage drill has no evidence, so it's added as a mitigation with an owner, and residual comes out Medium. The rating runs on a different model from the drafting, and a reviewer can re-run it.")
clip("s-review", "We review every row, starting with the highest risk.", "review",
     "One in ten low-risk rows is pulled up at random for a closer look.",
     "Nothing is skipped. The order puts the riskiest rows with the weakest evidence first. Random checks make sure well-cited rows still get read. The project owner attests to the facts, the second line records its opinion, and the approver approves.")
clip("s-library", "Approved answers are reused on the next project.", "library",
     "An approved disruption risk becomes Helix's starting draft.",
     "Risks and controls approved before are tagged by risk type, business line and vendor. Projects on the same vendor platform inherit the controls already approved for it, here 12 of 40.")
clip("s-releases", "A new release reopens only the rows it affects.", "releases",
     "Helix 2.0 changes its model provider. Five rows reopen; 96 carry forward.",
     "Each approved assessment is saved as a snapshot. For Helix 2.0, the vendor moved to a new model provider and card history was added. Ops AI lists the five rows that depend on those, and the reviewer confirms the list before they reopen. The full reassessment stays on its normal cycle.")
clip("s-export", "The assessment goes to committee in our own template.", "export",
     "The audit trail shows every step for each row.",
     "The export uses our committee template, with sources and sign-offs in the appendix. One caveat: Word and Excel export doesn't exist in Ops AI yet. It's part of this build.")
clip("s-evaluation", "We measure its mistakes on past assessments before relying on it.", "evaluation",
     "A prompt change is tested against 40 past assessments held out for this.",
     "Before any output is used in a decision, Model Risk Management validates the tool, like any other model. The test set is 40 past assessments, kept out of templates and the answer library, with ratings agreed by two reviewers. We track material errors per assessment. We report how often drafts are accepted, but we don't set a target for it, because that would reward accepting drafts.")

# ── What already runs ──────────────────────────────────────────────────────────────────────────────────────────────
clip("opsai-version", "Ops AI already tests a new version before it goes live.", "real-version",
     "A new agent version answers side by side with the approved one.",
     "From here on it's real footage from Ops AI today. A new version of an agent is tested against the approved version, with sources, before anyone can publish it. The drafting in the Risk area would be governed the same way.", real=True)
clip("opsai-audit", "Ops AI already records every change in an audit log.", "real-audit",
     "Who published, approved and changed what, newest first.",
     "Also real footage. Every policy change, approval, access grant and sign-in is recorded. The Risk area adds its own records to the same log.", real=True)
say("whyextend", "It runs inside our controls, so there is no new vendor to assess.",
    "Same sign-in, same approvals, same audit log as the rest of Ops AI.",
    "That's the main reason to build this into Ops AI. It runs in our estate, on approved models, and no outside company holds our assessment evidence. If a vendor does one part better, such as spotting AI features in vendor products, we can buy that part and feed it in.")

# ── Pilot ──────────────────────────────────────────────────────────────────────────────────────────────────────────
add("iteration")
write("iteration", """
<section id="iteration" class="say alt" data-transition="fade">
<h2>The first test is two or three Helix third-party risks.</h2>
<ol class="steps"><li>Start from Helix's approved Day 1 evidence</li><li>Read it against the L2 taxonomy and our policies</li><li>Write each risk separately: risk of, due to, resulting in</li><li>Test each control against its expected objective</li></ol>
<aside>We start small. Two or three third-party risks on Helix, with their controls matched and the evidence cited. If those hold up, we turn the fields into reusable ones and roll out the way any other Ops AI change rolls out.</aside>
</section>""")

add("pilot")
write("pilot", """
<section id="pilot" class="say" data-transition="fade">
<h2>A seven-week pilot on Helix, run beside today's process.</h2>
<div class="two">
<div><p class="k">AI Accelerator</p><ul><li>Builds the CRA and TPRA types</li><li>Drafts Helix's assessments</li><li>Registers the tool as a model</li></ul></div>
<div><p class="k">Second-line AI risk</p><ul><li>Shares past CRAs and TPRAs</li><li>One reviewer, a few hours a week</li><li>Grades each draft</li></ul></div>
</div>
<p class="foot">Leads: [AI Accelerator lead] · [Second-line lead]</p>
<aside>The pilot runs next to the normal process, so nothing depends on it. We build the two assessment types from past assessments, draft Helix's, keep a test set aside and register the tool in the model inventory. The second line gives us past assessments, the taxonomy and the scoring matrix, and one reviewer to grade drafts against what the normal process produced.</aside>
</section>""")

say("decide", "At week seven, the second line decides whether to go further.",
    "The measure is material errors per assessment. No pilot output is used in a decision before validation.",
    "If the error rate is where the second line wants it, the next step is Model Risk Management validation and choosing the next assessment types. If not, we stop or fix it. Either way it's the second line's call.", cls="dark")

# ── Appendix ───────────────────────────────────────────────────────────────────────────────────────────────────────
write(add("vantaref"), f"""
<section id="vantaref" class="scr" data-transition="fade">
<p class="eyebrow">APPENDIX</p>
<h2>Setting up an assessment type</h2>
<div class="quad">
<div><div class="shot q"><span class="ph">Recording not included: re-record from the screens</span></div><p class="cap2">Likelihood and impact scales, learned from 14 CRAs</p></div>
<div><div class="shot q"><span class="ph">Recording not included: re-record from the screens</span></div><p class="cap2">Score bands and the action each needs</p></div>
<div><div class="shot q"><span class="ph">Recording not included: re-record from the screens</span></div><p class="cap2">The register columns we report on</p></div>
<div><div class="shot q"><span class="ph">Recording not included: re-record from the screens</span></div><p class="cap2">A reminder to update the written standard</p></div>
</div>
<aside>Reference only. The scales, the score bands that feed the heat map, the register columns, and a reminder to update the written standard when a scoring setting changes.</aside>
</section>""")
add("gaps")
add("sources")

# ── Edits to kept slides ───────────────────────────────────────────────────────────────────────────────────────────
def edit(sid, pairs):
    p = SLIDES / f"{sid}.html"
    s = p.read_text()
    for a, c in pairs:
        s = s.replace(a, c)
    p.write_text(s)



# Old slides replaced by the screens above.
for old in ["s-portfolio-x", "summary", "beforeafter", "opsai", "ia", "extras", "baseline", "policy", "method", "f12", "workbench", "f01", "f04", "register", "f05", "f06", "kb", "releases", "f11", "f10"]:
    (SLIDES / f"{old}.html").unlink(missing_ok=True)

deck = json.loads((ROOT / "deck.json").read_text())
deck["title"] = "Risk assessments in Ops AI"
deck["order"] = ORDER
deck["sections"] = {
    "s1": {"description": "Why", "start": "cover"},
    "s2": {"description": "Helix, screen by screen", "start": "s-portfolio"},
    "s3": {"description": "What Ops AI already does", "start": "opsai-version"},
    "s4": {"description": "Pilot", "start": "iteration"},
    "s5": {"description": "Appendix", "start": "vantaref"},
}
(ROOT / "deck.json").write_text(json.dumps(deck, indent=1, ensure_ascii=False) + "\n")

CSS = """
/* ===== screen slides with recordings ===== */
section.clip { padding: 56px 96px 40px; align-items: center; }
section.clip h2 { width: 1728px; margin: 0 0 28px 0; text-align: center; font-size: 56px; }
section.clip .shot { width: 1248px; height: 780px; }
.shot .ph { display: flex; height: 100%; align-items: center; justify-content: center; font-size: 28px; color: var(--body); background: var(--paper2); }
section.clip .clipcap { font-size: 28px; color: var(--body); margin: 20px 0 0 0; text-align: center; }
.real { display: inline-block; font-size: 18px; font-weight: 700; letter-spacing: 2px; text-transform: uppercase; background: var(--tint); color: var(--green-text); padding: 4px 12px; border-radius: 6px; margin-right: 14px; vertical-align: 3px; }
section.say { justify-content: center; }
section.say h2 { font-size: 72px; width: 1600px; margin: 0 0 40px 0; }
section.say .line { font-size: 36px; color: var(--body); width: 1500px; margin: 0; line-height: 1.35; }
section.say.dark .line { color: var(--mint-soft); }
.tiles5 { display: flex; gap: 24px; }
.tiles5 .t { width: 300px; height: 200px; border: 3px solid var(--green-text); border-radius: 14px; display: flex; flex-direction: column; align-items: center; justify-content: center; font-size: 56px; font-weight: 700; color: var(--ink); }
.tiles5 .t small { font-size: 24px; font-weight: 500; color: var(--body); margin-top: 8px; }
.tiles5 .t.ai { border-style: dashed; }
.example.wide { width: 1100px; }
.steps { width: 1500px; font-size: 36px; color: var(--ink); padding-left: 48px; margin: 0; line-height: 1.6; }
.two { display: flex; gap: 96px; }
.two .k { font-size: 32px; font-weight: 700; color: var(--green-text); margin: 0 0 12px 0; }
.two ul { font-size: 32px; color: var(--ink); padding-left: 36px; margin: 0; line-height: 1.6; }
.shot { flex: none; border: 2px solid var(--line); border-radius: 14px; overflow: hidden; background: #fff; box-shadow: 0 16px 48px rgba(11, 31, 58, .14); }
.shot img { width: 100%; height: 100%; object-fit: cover; object-position: top left; display: block; }
.cap2 { font-size: 24px; color: var(--body); margin: 8px 0 0 0; }
.quad { flex: 1; display: grid; grid-template-columns: 1fr 1fr; gap: 20px 40px; }
.shot.q { width: 824px; height: 300px; }
"""
css = (ROOT / "deck.css").read_text()
marker = "/* ===== screen slides with recordings ===== */"
css = css.split(marker)[0].rstrip() + "\n" + CSS
(ROOT / "deck.css").write_text(css)
print(len(ORDER), "slides:", " ".join(ORDER))
