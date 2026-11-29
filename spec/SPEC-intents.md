# Spec: intents — V1

Status: implemented for the skeleton's commands (Phase 1 walking skeleton). Module map:
`spec/phase1-capability-map.md`. Depends on `policy`.

## Objective
Turn the owner's spoken commands into actions locally, before any brain sees the words. Ahmad listens in English and
answers in plain English.

## Behaviour
- **Normalising.** Lowercase the transcript, drop apostrophes and punctuation (a colon survives only inside a clock
  time such as 7:30), and drop a leading "Ahmad"/"Ahmed" and any greeting before it ("hey", "okay").
- **Kill switch.** It matches whole words anywhere in the utterance, so "Ahmad, stop everything" and "can you stop
  everything you're doing" both halt, but "stop allowing that" doesn't. It runs first, with no brain, model or
  network call, and sets core's halt state. The socket server handles it inline, so it is never queued behind a
  brain call. A false match only stops Ahmad, which is the safe direction. The owner says "carry on" to resume.
- **Other commands** must match the whole normalised utterance, after dropping "please", "can you" and "could you".
  Anything else passes through unchanged to skills and the brains.
- **Tightening vs loosening.**
  - Commands that make Ahmad do less always work: halt, pause autonomy, start fresh.
  - Commands that make Ahmad do more need a verified speaker: resume after a halt, resume autonomy. Without it,
    Ahmad refuses and says why, so a TV or another person can't loosen anything.
  - Until the wake-word speaker check exists, a turn started with the hotkey is verified (someone is physically at
    the laptop). A turn heard in the follow-up window is not. The `ahmad hear` harness takes `--verified`.

| Command | Phrasings | Loosens |
|---|---|---|
| halt | stop everything, stop all, halt everything, emergency stop | no |
| resume after halt | carry on, resume, start again, you can carry on | yes |
| pause autonomy | pause autonomy, don't do anything on your own, stop doing things on your own | no |
| resume autonomy | resume autonomy, you can do things on your own again | yes |
| start fresh | start fresh, start over, new conversation, forget this conversation | no |
| status | are you there, status, are you stopped | no |
| force a brain | use Claude (for this), ask Claude, use NIM, do it locally, keep it local (anywhere in the request) | no |

- **Brain override** is removed from the utterance and passed to the router with the rest.
- **Replies** are short plain-English sentences, such as "Okay, I've stopped everything."

## Success criteria (implemented and tested)
1. Every phrasing in the table has its own test.
2. The kill switch halts within 100 ms while every brain is mocked as hanging or failing, and no brain is called.
3. The kill switch fires mid-sentence. No other command does: "can you resume the download" passes through.
4. Every loosening command is refused without a verified speaker, and nothing changes. Every tightening command
   still works.
5. A follow-up turn sent as unverified can't resume after a halt.

## Next (deferred from the skeleton)
| Command | Phrasings |
|---|---|
| read rules | what are my rules |
| always ask about X | always ask me about X |
| just do X | you can just do X, just handle X |
| what's waiting | what's waiting for me |
| undo | undo that, cancel that |
| approval reply (only while an approval is being asked) | yes, no, confirm, change it to … |

X in rule commands is matched against an alias list per policy kind, such as "newsletters" → `organise.newsletter`.
An unknown X gets "I don't know what that covers yet", and no rule is saved. "You can just do X" for a floored kind
is refused with the reason said. Approval replies outside an open approval pass through unchanged.

## Boundaries
- Always: all phrasings live in one table in code, so adding one is a one-line change plus its test.
- Ask first: removing a kill-switch phrasing.
- Never: call a brain or the network from this module.

## Out of scope (deferred)
- Voice settings ("speak faster"), wake sensitivity.
- Learning new phrasings automatically.
