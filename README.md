# ⚖️ Critic-Refine Skill (v1.1.0)

> **Stop trusting the first LLM draft.** `critic-refine` is an adversarial 3-tier verification skill for autonomous AI coding agents (Hermes Agent, Claude Code, Cursor, OpenCode) that forces your agent to act as a **Generator**, a **Polymorphic Critic**, and an **Arbitrating Judge** before outputting a single line of production code.

[![Version](https://img.shields.io/badge/version-1.1.0-amber.svg)](#)
[![License: MIT](https://img.shields.io/badge/License-MIT-stone.svg)](LICENSE)
[![Agent Compatible](https://img.shields.io/badge/Agent-Hermes%20%7C%20Claude%20Code-bronze.svg)](#)

---

## 🚨 The Problem: "First-Draft Sycophancy" in AI Coding Agents

When you ask an LLM or coding agent to design a distributed architecture, write a concurrent worker, or secure an API endpoint, two things usually happen:
1. **Retroactive Rationalization:** The model writes the first plausible implementation that comes to its token stream and spends the rest of the response justifying why it's "production-ready."
2. **Sycophantic Self-Review:** Even when you ask the model to *"review your own code,"* it shares the same context window as its own justifications—leading to confirmation bias and rubber-stamp approvals (`98/100 LGTM!`).

`critic-refine` fixes this at the cognitive routing level.

---

## 🧠 How `critic-refine` v1.1.0 Works (The 3-Tier Adversarial Engine)

Instead of generating boilerplate immediately, the skill hijacks the agent's internal reasoning (Thinking / Scratchpad) or spawns isolated sub-agents to run a **3-phase adversarial tribunal**:

```text
+-------------------------------------------------------------------------+
| PHASE 1: THE GENERATOR (Dense Logical Blueprint v1)                     |
| -> Function signatures, state structs, concurrency locks, SQL/API flow  |
| -> Zero boilerplate, zero comments — preserves context window attention |
+------------------------------------+------------------------------------+
                                     |
                                     v
+-------------------------------------------------------------------------+
| PHASE 2: THE POLYMORPHIC CRITIC (Ruthless Domain Inspection)            |
| -> Dynamically instantiates the harshest domain persona:                |
|    (Principal Rust Systems Eng, Staff DBA, Lead SecOps, DistSys Arch)   |
| -> Anti-Complacency Rule: FORBIDDEN from approving Draft v1 as-is       |
| -> Must surface >= 3 concrete failure vectors (race conditions, O(n^2), |
|    partial network partitions, memory leaks, API hallucinations)        |
| -> Optional `mode:<focus>` allocates 80% of attack surface to 1 axis    |
+------------------------------------+------------------------------------+
                                     |
                                     v
+-------------------------------------------------------------------------+
| PHASE 3: THE ARBITRATING JUDGE (Mental Dry-Run & Deductive Scoring)     |
| -> Simulates hostile execution (null payloads, 100x concurrency spike,  |
|    mid-transaction disk crash)                                          |
| -> Patches the architecture (up to 2 internal feedback loops)           |
| -> Explicitly documents every technical trade-off sacrificed            |
| -> Applies a strict deductive rubric starting from 100 pts              |
+-------------------------------------------------------------------------+
```

---

## 🔥 Key Innovations in v1.1.0

### 1. Dense Logical Blueprinting (Context Preservation)
In Phase 1, the Generator is forbidden from writing verbose boilerplate. It emits a **compact technical blueprint** so the Critic inspects pure state transitions, locks, and algorithmic complexity without drowning in syntax noise.

### 2. Zero-Context Blind Audit (`delegate_task` Deep Mode)
When touching **$\ge 3$ files** or when triggered with the `deep` keyword, `critic-refine` spawns an isolated sub-agent for the Critic role.
Crucially, it passes **only** the user's raw prompt and the Draft v1 blueprint—**stripping out the Generator's reasoning**. The Critic audits blind, eliminating confirmation bias.

### 3. Anti-Sycophancy Deductive Rubric
Instead of arbitrary "vibes-based" confidence scores, the Judge starts at **100 points** and deducts strictly:
- **`-5 pts`** per unverified environment or infrastructure assumption
- **`-5 pts`** per non-isolated critical external dependency
- **`-10 pts`** per edge case delegated to the caller

### 4. Polymorphic Focus Modes (`mode:<focus>`)
Steer 80% of the Critic's adversarial budget toward your primary constraint:
- `critic-refine mode:security` — Input sanitization, auth bypass, SSRF, timing attacks, injection vectors
- `critic-refine mode:performance` — Allocations, hidden $O(n^2)$ loops, lock contention, batching
- `critic-refine mode:low-latency` — P99 tail latency, zero-copy paths, connection pooling
- `critic-refine mode:cost` — Token/API call minimization, caching tiers, compute footprint

---

## 📦 Installation

### Option A: Hermes Agent
Drop `SKILL.md` into your Hermes skills directory:
```bash
mkdir -p ~/.hermes/skills/software-development/critic-refine
curl -sL https://raw.githubusercontent.com/manny-ruesch/critic-refine-skill/main/SKILL.md \
  -o ~/.hermes/skills/software-development/critic-refine/SKILL.md
```

### Option B: Claude Code / Cursor / Custom Agents
Copy [`SKILL.md`](./SKILL.md) into your `.claude/commands/critic-refine.md` or `.cursor/rules/critic-refine.mdc`.

---

## 🚀 Usage Examples

**Explicit Invocation:**
```text
/critic-refine Design an idempotent webhook ingestion worker in Python using Redis streams that survives mid-batch crashes without duplicate downstream side effects.
```

**Targeted Security Audit (`mode:security`):**
```text
/critic-refine mode:security Write a multi-tenant JWT + API key validation middleware in FastAPI with Redis rate-limiting.
```

**Multi-File Blind Sub-Agent Audit (`deep`):**
```text
/critic-refine deep Audit and refactor our payment reconciliation pipeline across webhook_handler.py, ledger.py, and retry_queue.py.
```

---

## 📋 Strict Output Contract

Every response generated under `critic-refine` follows a deterministic 4-block structure:
1. **🕵️‍♂️ Audit Report (`Persona: [Adopted Domain Expert]`)** — Exact `[Category] : Flaw detected -> Fix injected` mappings.
2. **⚖️ Compromises & Trade-offs** — Explicit `[Privileged Axis] vs [Sacrificed Axis]` operational impact.
3. **🏆 Validated Solution (Production-Ready)** — Complete, typed, error-handled implementation.
4. **🛡️ Confidence Score & Residual Risks** — Deductive score (`/100`) + 2 concrete production monitoring alerts.

---

## 💬 Feedback & Contributions

I built `critic-refine` to stop my agents from shipping subtle race conditions and happy-path code.
- **Try it on your nastiest concurrency or architecture prompt** and open an Issue with the before/after!
- Have an idea for a stricter deductive rule or a new polymorphic persona? PRs and discussions are welcome.

## 📄 License
MIT © [Manny Ruesch](https://github.com/manny-ruesch)
