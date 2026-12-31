---
name: spec-review
description: Review OpenSpec planning artifacts for formatting problems (Markdown, Mermaid diagrams, tables) and for consistency across proposal, specs, design and tasks. Use after editing a change, before implementation, or when the user asks to review or check a plan or spec.
---

Checks an OpenSpec change for problems that `openspec validate` doesn't catch. Report findings first. Fix mechanical formatting problems
directly when the user has asked for fixes or when you just made the edit that caused them. Report semantic problems and don't silently resolve them.

**Input:** a change name. Default: the change being worked on, or ask if there are several.

## 1. Structural validation

```bash
openspec validate <change> --strict
```

## 2. Formatting checks

1. **Run the bundled checker** on every Markdown file in the change:

   ```bash
   python3 -I .claude/skills/spec-review/check_md.py openspec/changes/<change>
   ```

   It flags these problems:
   - Mermaid lines that will break rendering: `;` in sequence-diagram messages or notes (Mermaid treats it as a line break),
     `<word>` placeholders (stripped as HTML; use `{word}`), and unquoted `(`, `)`, `<` or `>` inside `[...]` node labels;
   - `|` inside inline code in table rows, which splits the cell;
   - fenced code blocks without a language;
   - lists that come straight after a line of text with no blank line.
2. **Use editor diagnostics too,** if an IDE diagnostics tool is available (for example `mcp__ide__getDiagnostics`), for markdownlint
   results. Don't download linters with `npx` or `pip`; use only what is already installed.
3. **Check by eye what the checker can't:**
   - diagrams that cram several scenarios into one (split them);
   - tree or layout blocks written in compressed `{a,b}` notation (draw a real tree);
   - very long table cells (move detail into prose).

## 3. Consistency checks

- **Capabilities:** every capability in `proposal.md` has a `specs/<name>/spec.md`, and vice versa.
- **References:** every design reference (`D7`, `D18`, …) points to a section that exists, and every task that cites a spec or design section points to a real one.
- **Shared names:** if the design has a shared-definitions section (names, config keys, metrics), the specs and tasks use those names exactly.
- **Retired terms:** read the design's resolved-decisions table and the questions files, list every term a decision replaced or
  removed, and search the change for leftovers. Mentions that explain the decision itself are fine.
- **Cross-layer agreement:** data-model fields used in the API, UI, sequence diagrams and tasks exist in the data model, with the same names.
  The same goes for state names, error codes and CLI commands.
- **Decisions reflected:** each resolved decision appears in the specs, not only in the design.
- **Tasks cover specs:** each requirement has at least one task that builds it and one that tests it.

## 4. Report

List findings ordered by severity, each with `file:line`, what's wrong and the suggested fix:

1. **Broken:** won't render, or contradicts a decision.
2. **Inconsistent:** artifacts disagree.
3. **Cosmetic.**

Say what you fixed and what you left for the user. Re-run the checker and `openspec validate --strict` after any fixes.

Re-read a file right before editing it. Other agents may be editing the same change, so don't revert their changes; report any conflicts.
