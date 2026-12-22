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

1. Run `k-graph-ontology <graph> --brief`: the folders, what they hold and a few names in each.
2. Read the project's top-level documents (README, design docs) so the names match how the team
   speaks about the project.
3. Write `.kgraph-ontology` in the repository's `.k-graph` folder (if the repository has one at
   its root, the older place, move it there), one rule per line:
   `Domain > Sub-domain: regular-expression` or `Domain: regular-expression`. The regular
   expression is searched in repository-relative paths and the first matching line places a file.
   Put specific rules first. Include tests with the code they test.
4. A sub-domain with more than 60 entities is split into subjects, by file unless you name them.
   The brief ends with each large sub-domain and a sample of its entities' names. Name subjects
   by concept with `subject Name: regular-expression`, searched for (ignoring case) in an entity's
   name and the start of its text; add `@ Domain > Sub-domain` to limit a line to one part of the
   tree, and split a subject again with `subject Name > Sub-name: regular-expression`. Entities no
   line matches go to "Other". `subject * > Sub-name: ...` splits every subject of that level the
   same way. A data record (one card of a deck) is one entity, and its values are searched too,
   written `key=value`: group records by what they hold, such as
   `subject * > Ranged attacks: type=range\b`, not by their names.
5. Run `k-graph-ontology <graph> --rules .k-graph/.kgraph-ontology` and check the groups. Every
   large group should have a concept name; a file no rule matches is still grouped automatically.
6. Adjust until the top-level domains read like a map of the project. The memory bank regroups as
   soon as the file changes.
