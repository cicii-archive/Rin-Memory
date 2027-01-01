# Rin Memory

[简体中文](README.md) | **English**

**The only human-written part of this README.** I started with the ideas in MRAgent and worked out the broad strokes of the architecture through a lot of back-and-forth with ChatGPT-6.3-Astra, Gemini-Neon, and Claude-Fable5.2. I asked questions, weighed the options, and decided what to keep. AI did most of the coding and testing and came up with most of the acceptance criteria. I’ve only tried the system myself for two days. Pretty much textbook vibe coding.

I know the full experience depends heavily on the surrounding ecosystem. The memory engine can run on its own, but my setup uses Codex hooks and DeepSeek for graph building and multi-hop reasoning, among other things. It takes some work to get all of that running. I’m a hobbyist who only recently got interested in AI, and there are still plenty of rough edges. I’m putting this up here to share my thinking. I’d love to hear what you’d do differently and learn from your ideas.

I’ll let my AI take it from here.

---

## Design Philosophy

**When a user says “Let’s pick up where we left off on that delivery,” can the assistant remember that the requirements changed along the way?**

Rin Memory is a memory engine that searches the original conversation for clues. A new message can trigger retrieval before the assistant even realizes it’s missing something. Imagine this earlier exchange.

> **User** — For PINE51, deliver both PDF and CSV.
>
> **User** — Correction. Drop the CSV and keep the original files.
>
> **Assistant** — Only the PDF draft is ready. It hasn’t been accepted yet.

With only the first message, the assistant might deliver an unwanted CSV. The second alone leaves it guessing how far the PDF got. With all three, it can pick up the draft, preserve the originals, and leave final approval pending.

> **Recalling an experience and correctly deciding it doesn’t apply counts as successful recall.**

That’s why Rin preserves the original wording and the order of the conversation. The earlier request explains why CSV came up. The correction determines what to deliver now. We evaluate retrieval, delivery, and use separately to see where evidence went missing or how it was misapplied.

## Key Features

| Feature | How it helps the assistant |
| --- | --- |
| **Recall from the current message** | With automatic integration enabled, a user message triggers local search. Lexical matching finds exact project IDs. Optional embeddings of messages and cues help when the wording changes. |
| **Asynchronous retrieval** | Local evidence arrives first. When further exploration is useful and authorized, a background search follows links in the event graph while the assistant works on tasks that don’t depend on the missing information. |
| **The model chooses when to wait** | If an exact quote could change the next decision, the answering model can call `wait_for_memory()` once per turn. The default limit is 20 seconds. |
| **Original wording and provenance** | Tags help locate evidence. The answering model gets original messages or clearly marked excerpts with speaker, time, and source information so it can check who asked for what and who changed it. |
| **Pointer-only multi-hop search** | The search model selects message IDs for delivery or further exploration. Local code checks permissions and fetches the original text. The answering model interprets it. |
| **Progressive delivery** | Evidence can arrive on user input, after a tool call, during an explicit wait, or when restoring context after compaction. If multi-hop search selects a message that didn’t fit in the first batch of the same turn, the next tool callback can prioritize one such message. |
| **Cross-project recall** | Approved projects can share original messages while each window keeps its own active candidates. A question about an earlier export plan can reach another project. A caller can limit the same search to the current project with `mode="local"`. |
| **Retrieval diagnostics** | Local samples record candidate scores, filtering decisions, budget limits, and timing. They can help explain whether a correction ranked too low, didn’t fit in the first batch, or surfaced too late. |

[Design](docs/architecture.md) · [Offline demo](examples/quickstart.py) · [API guide](src/rin2/README.md) · [Experiments and limitations](docs/evaluation.md) · [Data handling](docs/privacy.md)

## How a new message brings back an earlier conversation

Solid arrows show local retrieval and delivery. Dashed arrows show optional remote exploration. Both paths contribute message IDs to the same candidate pool. The answering model can pick up new evidence the next time it reads from that pool.

```mermaid
flowchart TD
    Q(["Current message"]) --> L["Local search<br/>Text and optional vectors"]
    L -->|"Local matches"| C["Active candidates"]
    L -.->|"Approved matches"| H["Background search<br/>Follow the event graph"]
    H -.->|"More IDs"| C
    C --> D["Check access and dedupe<br/>Fetch text within budget"]
    D -->|"Messages or excerpts"| M["Answering model"]
    M -->|"Wait once if needed"| D
    M --> R(["Answer the current request"])
    classDef local fill:#e0f2fe,stroke:#0284c7,color:#0c4a6e
    classDef remote fill:#f3e8ff,stroke:#9333ea,color:#581c87
    classDef model fill:#dcfce7,stroke:#16a34a,color:#14532d
    class L,C,D local
    class H remote
    class M,R model
```

Suppose the first batch contains only the original delivery request and the draft status. While the assistant inspects the draft, background search finds the message canceling the CSV. The tool callback can bring that correction back. If key evidence is still missing when it’s time to deliver, the assistant can choose to wait once. A timeout doesn’t prove the requirements never changed.

## Two engineering trade-offs

**Retrieving one correction ten times still gives us one correction.** Dropping the CSV for PINE51 tells us little about the next report. Rin keeps individual experiences and leaves long-term preferences and personality traits unclassified. The trade-off is that the assistant may have to piece together a genuine habit from scattered conversations each time it matters.

**The assistant can open a draft while retrieval continues. Before overwriting an original, it needs to check whether it may do so.** We let the answering model decide when to wait, knowing that some evidence will arrive too late for a quick reply. When evidence is missing, the assistant remains responsible for pausing actions that could cause harm.

[Design boundaries and trade-offs (Chinese)](docs/design-boundaries.md) explains which decisions have changed, how to read the budgets, and which failures we report separately.

## Try the offline demo

Run this command from the repository root with Python 3.11 or later. The demo uses only the standard library. It creates two synthetic projects in a temporary directory and cleans up when it exits. You don’t need an API key, a model download, or a desktop integration.

```sh
python -B -X utf8 examples/quickstart.py
```

The demo prints the three messages shown above in their original Chinese.

```text
1 user PINE51 交付 PDF 和 CSV。
2 user 更正，取消 CSV，保留原件。
3 assistant 只完成 PDF 草稿，尚未验收。
```

Try changing `PINE51` in both the stored message and the question in the [example](examples/quickstart.py). The assertions also check that messages survive a restart, projects stay isolated by default, and explicit sharing can be revoked. This demo uses lexical search alone. It prints the evidence the engine retrieved. The application integrating Rin generates the final answer.

## Related Work

When a user says “keep going,” the assistant may have no idea it missed a later correction. In Rin, the current message automatically triggers local retrieval. Search continues in the background, and the answering model decides whether to wait for more evidence. Our [architecture notes from December 17, 2026](docs/history/design-v1.md) describe this division of responsibilities.

**[MRAgent](https://arxiv.org/abs/2606.06036v1) (Ji et al., 2026) inspired how we organize clues and follow evidence.** Its Cue–Tag–Content graph connects cues, tags, and memories. The search path changes as evidence accumulates. In Rin, content nodes point to the original messages. The multi-hop model selects message IDs for delivery or further exploration. Local code checks permissions and fetches the text.

**[TAGGRAPH v2](https://arxiv.org/abs/2612.36145v1) (Chen et al., 2026) informed a later change to cue extraction.** The paper organizes interactions with hierarchical Who, What, When, Where, Why, and Extra tags. We added How and use 5W1H + Extra as a checklist in our [graph-building prompt](src/rin2/deepseek.py). Rin stores a flat set of cues. Cue embeddings fill any candidate slots left open after lexical search and a vector search over the original messages.

**[SPECTRA](https://arxiv.org/abs/2612.44151v1) (Huang et al., 2026) also uses pointers to select original evidence.** It uses a three-layer index and a specially trained navigator to search long task trajectories. We were already using pointers to guide retrieval in Rin when we read the paper. Its `inspect_span` tool inspired us to try reading a few more messages before or after a match. In a paired replay of 74 questions, widening the window didn’t improve the hit rate for the target messages. We kept the [existing multi-hop search](src/rin2/graph.py) as the default.

## Where to start reading

The detailed guides are currently in Simplified Chinese.

| Question | Start here |
| --- | --- |
| Why did we make these design choices? | [Design overview](docs/architecture.md) · [Early architecture decisions](docs/history/design-v1.md) |
| What code runs during a search? | [Engine](src/rin2/engine.py) · [Graph building and multi-hop search](src/rin2/graph.py) · [Message delivery](src/rin2/delivery.py) |
| How do I integrate Rin into my application? | [Second-generation API and host interfaces](src/rin2/README.md) · [Privacy and deployment checklist](docs/privacy.md) |
| How do we tell whether a change helped? | [Evaluation and known failures](docs/evaluation.md) · [V1–V4 acceptance cases (Chinese)](benchmarks/acceptance/README.md) · [Historical answers and scoring notes (Chinese)](benchmarks/acceptance/answers/README.md) · [20 retrieval cases](benchmarks/README.md) · [Automated tests](tests/) |
| How did the first generation work? | [Local archives and manual lookup](docs/legacy.md) |

## Scope

This repository contains source code for research and experimentation. The second-generation engine runs independently. The Windows desktop adapter is included as a reference. The repository excludes personal configuration, an automatic installer, real conversation archives, and raw evaluation data.

The desktop adapter handles pause, resume and per-turn recording exclusions in the second generation by default. New users can run it with just `src/rin2/`. Existing installations can opt into shared controls with the first generation. With [optional Rin folder consent](src/rin2/README.md#rin-roots), child projects share the engine without needing their own legacy archives. Approval covers future projects under the same folder. Sending excerpts to DeepSeek requires a separate opt-in. Check the [desktop prerequisites](src/rin2/README.md#desktop) first. Optional local semantic search uses Ollama and BGE-M3. Remote graph building and multi-hop search require separate permission and configuration. The default demo leaves these features off.

**Known limitation.** Retrieval can miss a later correction or revocation. Before overwriting, deleting, or publishing anything, check the current authorization and the actual state of the work.

## License and citation

Copyright 2026 cicii-archive

The source code and documentation are licensed under the [Apache License 2.0](LICENSE). Third-party models and services are subject to their providers’ terms.

If you draw on these ideas in a paper, article, or project, please consider citing **cicii-archive · Rin Memory**. See [CITATION.cff](CITATION.cff) for citation metadata. When reproducing an experiment, please include the commit or version you used.
