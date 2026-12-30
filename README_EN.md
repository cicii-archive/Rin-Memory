# Rin Memory

[简体中文](README.md) | **English**

**The only human-written part of this README.** I started with the ideas in MRAgent and worked out the broad strokes of the architecture through a lot of back-and-forth with ChatGPT-6.3-Astra, Gemini-Neon, and Claude-Fable5.2. I asked questions, weighed the options, and decided what to keep. AI did most of the coding and testing and came up with most of the acceptance criteria. I’ve only tried the system myself for two days. Pretty much textbook vibe coding.

I know the full experience depends heavily on the surrounding ecosystem. The memory engine can run on its own, but my setup uses Codex hooks and DeepSeek for graph building and multi-hop reasoning, among other things. It takes some work to get all of that running. I’m a hobbyist who only recently got interested in AI, and there are still plenty of rough edges. I’m putting this up here to share my thinking. I’d love to hear what you’d do differently and learn from your ideas.

I’ll let my AI take it from here.

---

Rin Memory is a memory engine built around the original words of a conversation.

**When a user says “Let’s pick up where we left off on that delivery,” can the assistant remember that the requirements changed along the way?**

Imagine this exchange from an earlier conversation.

> **User** — For PINE51, deliver both PDF and CSV.
>
> **User** — Correction. Drop the CSV and keep the original files.
>
> **Assistant** — Only the PDF draft is ready. It hasn’t been accepted yet.

An assistant that recalls only the first message might deliver an unwanted CSV. The second message alone leaves it guessing how much work is done. Rin keeps all three messages in chronological order. The index helps find them, and the model answering the user decides which requirements still apply.

[Design](docs/architecture.md) · [Offline demo](examples/quickstart.py) · [API guide](src/rin2/README.md) · [Experiments and limitations](docs/evaluation.md) · [Data handling](docs/privacy.md)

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

## How a new message brings back an earlier conversation

```mermaid
flowchart LR
    A[Approved visible messages] --> B[(Original messages)]
    B --> C[Lexical index]
    B -. Optional .-> D[Local embeddings]
    B -. Approved excerpts .-> E[Events and cues]
    Q[Current question] --> F[Local search]
    C --> F
    D --> F
    E -. Cue embeddings .-> D
    F --> G[Active candidates]
    F -. Approved search seeds .-> H[Async multi-hop search]
    E --> H
    H -->|Message IDs| G
    G --> I[Check permissions and fit messages to budget]
    B --> I
    I --> J[Answering model]
```

- **Store first, index in the background.** Lexical search can find a message as soon as the write completes. Embeddings and the event graph can follow later.
- **Deliver early and keep searching.** Local results arrive first. Background search follows additional clues. If key evidence is missing, the answering model can choose to wait once per turn.
- **Keep the original wording.** DeepSeek generates tags for retrieval. The answering model receives the original messages with source references, or excerpts with their boundaries marked.
- **Let the model rule out a memory.** An experience can come to mind and still be irrelevant to the current task. We evaluate retrieval, delivery, and use separately.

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
| How do we tell whether a change helped? | [Evaluation and known failures](docs/evaluation.md) · [Synthetic tests](tests/) |
| How did the first generation work? | [Local archives and manual lookup](docs/legacy.md) |

## Scope

This repository contains source code for research and experimentation. The second-generation engine runs independently. The Windows desktop adapter is included as a reference. The repository excludes personal configuration, an automatic installer, real conversation archives, and raw evaluation data.

**Automatic desktop integration requires an initialized first-generation archive and matching workspace paths.** Check the [desktop prerequisites](src/rin2/README.md#desktop) first. Optional local semantic search uses Ollama and BGE-M3. Remote graph building and multi-hop search require separate permission and configuration. The default demo leaves these features off.

**Known limitation.** Retrieval can miss a later correction or revocation. Before overwriting, deleting, or publishing anything, check the current authorization and the actual state of the work.

## License and citation

Copyright 2026 cicii-archive

The source code and documentation are licensed under the [Apache License 2.0](LICENSE). Third-party models and services are subject to their providers’ terms.

If you draw on these ideas in a paper, article, or project, please consider citing **cicii-archive · Rin Memory**. See [CITATION.cff](CITATION.cff) for citation metadata. When reproducing an experiment, please include the commit or version you used.
