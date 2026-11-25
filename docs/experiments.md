# Experiments

This file lists the experiments we plan to run, so we can divide the work and track
what is done. Each experiment has an ID, a goal, a setup, and a status. Update the
status as you go (`idea` → `planned` → `running` → `done`) and add a link to the
results when done. Add new ideas at the end of the right section.

## The task

Given one senator and one Senate roll-call vote, predict whether the senator voted
**Yea** or **Nay**. (Other positions, like Not Voting or Present, are left out.)

## What the model can use

Each example can include any of these, depending on the experiment:

| Input | Table | Example |
|---|---|---|
| The vote itself | `rollcalls`, `measures`, `measure_summaries` | "Motion to invoke cloture on S. 5, the Laken Riley Act", with the bill's summary |
| The senator's past votes | `votes` | how the senator voted on earlier roll calls |
| Affiliations | `affiliations` | party, caucus, state on the vote date |
| Biography | `bios` | the senator's Wikipedia article as it was before the vote |
| Floor speeches | `speeches` | what the senator said on the floor before the vote |

**Time rule:** every input must be dated before the vote. For example, a vote in May
2018 uses the bio version from April 1, 2018 or earlier, never a later one.

## Train and test split

- **Train:** votes from `scope_start` (2013-01-03) up to the model's training cutoff.
- **Test:** votes after the cutoff. The model can't have read about these votes
  during its own pre-training, so the test is fair.

## How we measure success

- **Accuracy:** share of test votes predicted correctly.
- **Accuracy on "breaks":** the same, but only on votes where the senator voted
  against the majority of their own caucus. Most votes follow the party line, so
  these are the hard cases, and they show whether the model learned more than party.
- Every result is compared with the baselines in section 1.

---

## 1. Baselines

Simple rules that need no model. A model is only interesting if it beats them.

**B1. Always Yea** · Status: idea
- Goal: the score of always guessing the most common answer.

**B2. Caucus majority on the same vote** · Status: idea
- Goal: the score of pure party-line voting.
- Setup: predict whatever most of the senator's caucus voted on that roll call.
- Note: uses other senators' votes on the same vote, so it is a reference point
  only, not something a model may use.

**B3. Past party loyalty** · Status: idea
- Goal: party-line voting using only past information.
- Setup: predict "votes with the caucus majority" for senators who did so often
  before the cutoff, using each senator's own pre-cutoff record.

## 2. Prompting an existing model (no training)

**P1. Zero-shot** · Status: idea
- Goal: can an off-the-shelf LLM predict votes from context alone?
- Setup: one prompt per test example with the vote description, affiliations, bio
  and recent speeches; the model answers Yea or Nay.
- Compare with: baselines.

**P2. Few-shot with past votes** · Status: idea
- Goal: do examples of the senator's past behavior help?
- Setup: P1 plus a handful of the senator's earlier votes (vote description and how
  they voted) in the prompt.
- Compare with: P1.

## 3. Training a model on one senator

**S1. One senator, all inputs** · Status: idea
- Goal: can a model learn one senator's voting from their past votes?
- Setup: `make-dataset --bioguide_id X`; train on that senator's train-window votes,
  test on their test-window votes.
- Compare with: baselines, P1/P2 for the same senator.

**S2. Several different senators** · Status: idea
- Goal: does S1 work for different kinds of senators?
- Setup: repeat S1 for a few senators chosen to differ: very loyal vs. often
  breaking with their caucus, long-serving vs. recent, Democrat vs. Republican.

## 4. Training one model on many senators

**G1. Pooled model** · Status: idea
- Goal: does one model trained on many senators beat one-senator models?
- Setup: `make-dataset --bioguide_id s1,s2,...`; each example states which senator
  it is about (name, affiliations, bio). About 380,000 training examples for all
  senators vs. at most ~3,800 for one.
- Compare with: S1/S2 on the same senators.

**G2. Group size** · Status: idea
- Goal: how much does the number of senators matter?
- Setup: random groups of 10, 50 and all senators (`--random N --seed S`; the seed
  makes the sample reproducible).

**G3. Groups of similar senators** · Status: idea
- Goal: do similar senators help each other?
- Setup: groups filtered by caucus, state or Congress (`--filter ...`), compared
  with random groups of the same size.

**G4. New senators** · Status: idea
- Goal: can a model predict senators it never saw vote?
- Setup: test on senators with no Senate votes before the cutoff (e.g. Moreno,
  Sheehy, McCormick), using a pooled model and their bio and affiliations.
- Note: a one-senator model can't do this at all.

## 5. Which inputs matter? (ablations)

Run on the best setup from sections 3–4, removing one input at a time and comparing
with the full version.

**A1. Past votes only** · Status: idea
- Setup: `--affiliations False --bios False --speeches False`.
- Question: are past votes alone enough?

**A2. No affiliations** · Status: idea
- Setup: `--affiliations False`.
- Question: how much does party/state information add?

**A3. No state / no party and caucus** · Status: idea
- Setup: remove only state, then only party and caucus.
- Question: which of the two matters?

**A4. No bios** · Status: idea
- Setup: `--bios False`.
- Question: do biographies help?

**A5. No speeches** · Status: idea
- Setup: `--speeches False`.
- Question: do floor speeches help?

## 6. If time allows

**E1. Votes the model may already know** · Status: idea
- Goal: does having read about votes during pre-training help the model predict them?
- Setup: test on older Congresses (before the model's cutoff), moving the train/test
  split back in time. Bios already have quarterly versions from 2013, so dated bios
  exist for any cutoff.
- Compare with: the same setup on post-cutoff votes.
