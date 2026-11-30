# Experiments

Status: `idea` → assignee (Serra / Saliha / Nikolai) → `done`. IDs are short codes by
section (B = baselines, P = prompting, S = one senator, G = groups, C = checks / analyses,
A = ablations, E = extra) so we can refer to experiments in chat and in results.

**Proposal mapping.** The proposal compares a party-line baseline (B) with three
conditions: a persona prompt (P1), a persona prompt with past votes (P2), and
fine-tuning on past votes (S, G). RQ1 = accuracy vs. the baseline; RQ2 = votes where
senators break with their party (homogenization); RQ3 = comparing the conditions;
RQ4 = error patterns (C). A and E go beyond the proposal.

**Setup.** Each example is one senator on one roll call. Input `x`: the voting matter
from `rollcalls`, plus optional information from `affiliations`, `bios`, `speeches`
and the senator's past `votes`, all dated before the vote (time rule). Output `y`:
the senator's position from `votes` (Yea / Nay; see open questions). `y` is the same
in every experiment; the tables give each experiment's input `x`. Train on votes
from `scope_start` to the model cutoff, test on votes after it. Metric: accuracy,
overall and on votes where the senator broke with their caucus majority.

## Baselines

Simple rules that need no model, used as yardsticks for every other result.
Senators vote with their party most of the time, so a rule like "vote with your
caucus" already gets most votes right. If an AI scores 91% but this rule scores 90%,
the AI adds only about one point, not 91. So we always report the AI's score next to
these baselines (RQ1). The baselines matter most for the votes where a senator breaks
with their party: the party-line rule gets every one of those wrong by definition,
so any of them the AI gets right is real evidence that it understands the individual
senator, not just their party (RQ2). B1 is the lowest bar; B2 is the proposal's
party-line baseline and the main number to beat; B3 is the same idea using only what
the senator did before, so it doesn't peek at other senators' votes that day.

| ID | Experiment | Status |
|---|---|---|
| B1 | Always Yea | idea |
| B2 | Caucus majority on the same roll call (reference only: uses other senators' votes) | idea |
| B3 | Senator's own pre-cutoff rate of voting with their caucus | idea |

## Prompting, no training (proposal conditions 1 and 2)

Here we use an existing model as it is, without training it, and ask it to vote
as the senator. In P1 the prompt tells the model who the senator is (party, state,
biography, recent speeches) and describes the vote. If P1 beats the baselines, the
model can reason from a description of a person to how they'd vote. In P2 the prompt
also shows how the senator voted on earlier roll calls. If P2 beats P1, seeing a
senator's actual past behavior helps the model capture them as an individual,
beyond their party and background. Together they answer whether prompting alone
is enough, before we spend effort on training.

| ID | Experiment | Input x | Status |
|---|---|---|---|
| P1 | Persona prompt: voting matter + affiliations + bio + speeches | rollcall + affiliations + bio + speeches | idea |
| P2 | Persona prompt + the senator's past votes as examples | P1 + past votes (as examples in the prompt) | idea |

## Fine-tuning on one senator (proposal condition 3)

Here we actually train the model: it learns from one senator's votes before the
cutoff, and we test it on that senator's votes after the cutoff. Comparing S1 with
P1 and P2 for the same senator answers RQ3: does training capture a senator better
than just describing them in a prompt? S2 repeats S1 for several quite different
senators, for example one who almost always votes with their party and one who often
breaks with it. If the model only does well on the loyal ones, it is mostly learning
party, not the person (RQ2).

| ID | Experiment | Input x | Status |
|---|---|---|---|
| S1 | One senator, all inputs (`--bioguide_id X`) | rollcall + affiliations + bio + speeches + past votes (one senator) | idea |
| S2 | S1 for several senators (loyal vs. often breaking with caucus, senior vs. new, D vs. R) | same as S1 | idea |

## Fine-tuning on groups of senators

Instead of one model per senator, we train one model on many senators at once;
each example says which senator it is about. This gives far more training data
(about 380,000 examples for all senators, versus at most about 3,800 for one), and
the model can learn patterns shared across senators. G1 compares this pooled model
with the one-senator models on the same senators: does more, shared data beat
specialization? G2 checks whether the number of senators in the group matters (10,
50, all). G3 checks whether training on similar senators (same caucus, same state,
same Congress) helps more than training on a random mix of the same size. G4 tests
senators who have no Senate votes before the cutoff at all, such as those who joined
in 2025: a one-senator model has nothing to learn from for them, but a pooled model
may still predict them from their bio and party.

| ID | Experiment | Input x | Status |
|---|---|---|---|
| G1 | Pooled model, senator identity in the input; compare with S1/S2 on the same senators | rollcall + affiliations + bio + speeches + past votes + senator identity | idea |
| G2 | Random groups of different sizes (`--random N --seed S`) | same as G1 | idea |
| G3 | Filtered groups: same caucus / state / Congress (`--filter`), vs. random groups of the same size | same as G1 | idea |
| G4 | Senators with no pre-cutoff Senate votes (e.g. Moreno), pooled model only | same as G1 (no past votes exist for these senators) | idea |

## Checks and analyses (run on every condition above)

These are not separate experiments but checks we run on the results of every
condition above. A model can score high overall while making every senator vote like
a typical member of their party, which hides exactly what the project is about. C1
checks this (RQ2): how often the model gets party-breaking votes right, and whether
each senator's predicted loyalty to their party matches their real loyalty or is
pulled toward the party average. C2 looks for where the errors are (RQ4): are they
worse for one party, for certain vote types (e.g. nominations vs. bills), or for
certain kinds of senators, especially moderates who often cross party lines? C3 repeats runs to see whether the model
gives the same answers each time, since a model that changes its votes randomly is
less trustworthy. C4 looks at concrete examples of right and wrong predictions, to
explain the numbers in the report. C5 looks at close votes, where moderates often
decide the outcome and party-line guessing is least reliable.

| ID | Analysis | Status |
|---|---|---|
| C1 | Homogenization (RQ2): accuracy on party-breaking votes; does each senator's predicted party loyalty match their real one, or are senators pulled toward their party? | idea |
| C2 | Errors by party, vote type and senator characteristics (RQ4), including how often a senator breaks with their party: moderates (e.g. Collins, Murkowski, Manchin) vs. reliable partisans | idea |
| C3 | Consistency: repeat each run a few times; do predictions change? | idea |
| C4 | Qualitative: examples of successes and failures, e.g. topical issues and party-breaking votes | idea |
| C5 | Close votes: results on roll calls decided by a narrow margin, where moderates often decide the outcome (uses final tallies to group results only, never as model input) | idea |

## Ablations (on the best setup above)

Take the best setup from above and remove one kind of input at a time, then
compare with the full version. If accuracy drops a lot when an input is removed,
that input matters; if it barely changes, the model doesn't really use it. For
example, A4 shows whether the biographies help at all, and A5 the same for speeches.
A1 keeps only past votes, to see whether behavior alone is enough. A2 and A3 show how
much the model relies on party and state.

| ID | Experiment | Input x | Status |
|---|---|---|---|
| A1 | Votes only: `--affiliations False --bios False --speeches False` | rollcall + past votes | idea |
| A2 | No affiliations | rollcall + bio + speeches + past votes | idea |
| A3 | No state; no party/caucus (separately) | as A2, keeping either party/caucus or state | idea |
| A4 | No bios | rollcall + affiliations + speeches + past votes | idea |
| A5 | No speeches | rollcall + affiliations + bio + past votes | idea |

## Extra (if time allows)

Optional, if there is time. E1 tests the model on older votes it may have read
about during its own pre-training (news, Wikipedia). If it does much better on those
than on recent votes, part of its skill is memory rather than simulation, which
supports our choice to test only on votes after the cutoff. E2 predicts whether the
senator votes at all (versus "Not Voting"), which the main Yea/Nay task leaves out.

| ID | Experiment | Input x | Status |
|---|---|---|---|
| E1 | Earlier Congresses with moving cutoffs: does seeing votes in pre-training help? | same as the best setup, on older votes | idea |
| E2 | Predict participation too (Voted / Not Voting) | same as the best setup; y = Voted / Not Voting | idea |

## Building the datasets

`make-dataset` (README "Make a dataset") builds the inputs of each experiment; X is a
senator's bioguide ID. Prompting runs (P) use only `test.jsonl`.

| ID | Command |
|---|---|
| P1 | `make-dataset --name P1-X --bioguide-id X --config configs/datasets/P1.yaml` |
| P2, S1 | `make-dataset --name S1-X --bioguide-id X` |
| S2 | `make-dataset --name S2-panel --bioguide-id X Y Z` |
| G1, G4 | `make-dataset --name G1-all --all --max-train-per-senator N`; G4 scores the senators with `has_train=false` |
| G2 | `make-dataset --name G2-r10-s0 --random 10 --seed 0` (also 50 and `--all`) |
| G3 | `make-dataset --name G3-D --random 10 --seed 0 --filter caucus=D` (or `state=…`, `congress=…`) |
| A1–A5 | `make-dataset --name A1-X --bioguide-id X --config configs/datasets/A1.yaml` (A2, A3-state, A3-party, A4, A5 alike) |

## Open questions (with suggestions)

- **Which model?** (Cutoff agreed: 2024-01-01, decisions.md D20.) It fixes the train/test split. Suggestion: Llama 3.1 8B Instruct.
  Its model card gives a pretraining cutoff of December 2023, so we train on votes up
  to 2023-12-31 (bios already include that date) and test on 2024 onward, as the
  proposal planned. It is open, widely used, and small enough to fine-tune with LoRA
  on a single GPU (e.g. UMich's Great Lakes cluster, or a free Colab GPU with 4-bit
  training).
- **Where to store results?** Suggestion: in the training repo, one folder per
  experiment (`results/<ID>/`) with the dataset config, the metrics (a small JSON or
  CSV) and the Hugging Face data version used. Large files (all predictions, trained
  model weights) go to Hugging Face, e.g. a `synth-senate/results` dataset and one
  model repo per trained model, linked from the results folder.
- **Issue area (RQ4, check C2).** The proposal listed issue area in RQ4, but the current data
  has no topic labels for votes, so we leave it out and analyze errors by party, vote
  type and senator characteristics.
- **`Not Voting`.** The main task is Yea/Nay, since Not Voting is mostly absence
  rather than a position on the measure (and is usually treated as missing in vote
  analysis). E2 predicts it separately.
