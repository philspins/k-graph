---
name: kgraph-ontology
description: Write or improve a repository's .kgraph-ontology rules file so k-graph's domains, sub-domains and subjects are named by concept rather than by folder. Use when asked to improve the grouping, or when the groups are only folder or file-kind names.
---

# Name the k-graph ontology by concept

k-graph groups nodes into domains, sub-domains, subjects and entities. Every level is a concept:
what a group's contents are about. Folder names are poor concept names (`Gh/Core` may be the
rules engine), and kinds of file or code are not concepts at all: never name a group "Classes",
"Methods", "Sections", "Documents" or "Data files". The repository's `.k-graph/.kgraph-ontology`
file names groups by concept; k-graph applies it deterministically.

## Principles

**Cover the whole domain.** Explore the full variety of what the repository holds before naming
anything: its entities (things with a name), classes (kinds of thing: card types, monster
families), relationships, and the rules and axioms the project states (a rulebook, design
decisions). The first version should be broad: every large part of the repository has a concept,
not only the part you looked at first.

**A network, not a tree with one centre.** The tree only says where an entity sits. What the
project knows is in the edges between entities. So:

- Do not make one group that everything hangs from ("Core", "Game", "Misc", "Other"). If one
  domain or subject holds most of the entities, it is a centre: divide it.
- Group by what entities hold and are about, never by their titles' wording, file names, order,
  numbering or first letter. A card belongs with the cards of its type and class, which its data
  says; a FAQ question belongs with the questions on the same topic.
- Keep each bottom group to about 10 entities, so no single group dominates.
- Check that the edges cross your groups. Groups that only refer to themselves, or that all
  refer to one hub, were cut in the wrong place.

**Balance description and function.** A good set of groups covers both:

- descriptive concepts: what things are, what they are made of, their attributes and where they
  are (classes, components, stats, map tiles);
- functional concepts: rules, causes, dependencies, sequences and oppositions (how a turn runs,
  what an effect causes, what depends on what, what replaces what).

A tree made only of "kinds of thing" has missed the functional half; one made only of processes
has missed the descriptive half.

## Relations

k-graph writes these edges itself, each with evidence. The right-hand column is the general
relation it stands for. Use the general relations as questions to ask of the repository when you
choose groups ("what is this part of?", "what does it depend on?").

| Relation | In the graph | Means |
|---|---|---|
| `[isA]` | `implements` (file → type); an entity's place in a group | class membership |
| `[partOf]` | `contains` (document → section → sub-section; file → record; type → member) | component |
| `[hasAttribute]` | `has_value` (file or record → a concept several share); a record's `facts` | property |
| `[relatedTo]` | `mentions` (section → code, data, concept); `links_to` (section → file) | association |
| `[dependentOn]` | not an edge | dependency |
| `[causes]` | not an edge | cause and effect |
| `[locatedIn]` | not an edge | place |
| `[occursAt]` | not an edge | time and sequence |
| `[derivedFrom]` | not an edge | origin |
| `[opposes]` | not an edge | contrast, alternative |

The last six are not written by the scanner. Use them two ways: as a reason for a group (the
steps of a round, in order, are one subject because of `[occursAt]`; the two ways to rest are one
because of `[opposes]`), and, where one matters and the graph cannot show it, save it as a note
with the k-graph `remember` tool, in this form, so it is found with the entities it names:

```
[[long rest]] takes place at [[end of round]] [occursAt]
[[short rest]] is the alternative to [[long rest]] [opposes]
```

Each such line names at least two entities and ends with one relation code. Do not repeat one
entity in every line: spread the lines over many entities.

## Examples

Avoid: one centre, and groups named by kind or by order.

```
Game > Classes: \.cs$
Game > Data files: \.json$
subject Questions 1 to 50 @ Game rules > Rulebook: ^faq
subject Core: .
```

Prefer: several concepts of similar weight, each with its code, tests, data and documents, and
subjects that follow what entities hold.

```
Rules engine > Combat: /Combat/|CombatTests
Rules engine > Movement and map: /Map/|/Movement/
Characters > Ability cards: data/character-ability-cards/|/Cards/
Scenarios > Scenario book: data/scenarios/|docs/design/scenarios/
subject * > Ranged attacks @ Characters > Ability cards: type=range\b
subject * > Healing @ Characters > Ability cards: type=heal\b
subject Faq > Looting @ Game rules > Rulebook: \bloot
subject Faq > Elements @ Game rules > Rulebook: \b(element|infus)
```

## Steps

1. Run `k-graph-ontology <graph> --brief`: the folders, what they hold and a few names in each.
2. Read the project's top-level documents (README, design docs) so the names match how the team
   speaks about the project.
3. Write `.kgraph-ontology` in the repository's `.k-graph` folder (if the repository has one at
   its root, the older place, move it there), one rule per line:
   `Domain > Sub-domain: regular-expression` or `Domain: regular-expression`. The regular
   expression is searched in repository-relative paths and the first matching line places a file.
   Put specific rules first. Include tests with the code they test.
4. A sub-domain with more than 60 entities is split into subjects, by file unless you name them;
   a group of more than 10 sections is then split by the headings they are under. The brief ends
   with each large sub-domain and a sample of its entities' names. Name subjects by concept with
   `subject Name: regular-expression`, searched for (ignoring case) in an entity's name, the
   start of its text, its values and its members; add `@ Domain > Sub-domain` to limit a line to
   one part of the tree, and split a subject again with `subject Name > Sub-name:
   regular-expression`. Entities no line matches go to "Other". `subject * > Sub-name: ...`
   splits every subject of that level the same way.
5. Group data by what it holds. A data record (one card of a deck) is one entity, and its values
   are searched too, written `key=value`: `subject * > Ranged attacks: type=range\b`. A value
   several records share is a concept of its own ("Solo", "Poison"), linked from every record
   that holds it: name a subject for concepts that belong together (`subject Conditions:
   ^(Poison|Wound|Stun|Muddle)$`), or they go where most of their holders are.
6. Run `k-graph-ontology <graph> --rules .k-graph/.kgraph-ontology` and check the groups against
   the principles above: every large group has a concept name, no group is a centre, bottom
   groups hold about 10 entities, and both descriptive and functional concepts are there. A file
   no rule matches is still grouped automatically.
7. Adjust until the top-level domains read like a map of the project. The memory bank regroups as
   soon as the file changes.

`k-graph-ontology <graph> --suggest` asks a model to draft the file, and `--deepen N` to divide
the groups that are still large; both send names from the repository to the Anthropic API, so
run them only when the user asks. Review what they write against the principles above.
