---
name: kgraph-ontology
description: Write or improve a repository's .kgraph-ontology rules file so k-graph's domains and sub-domains are named by concept rather than by folder. Use when asked to improve the grouping, or when the domains are only folder or file-kind names.
---

# Name the k-graph ontology by concept

k-graph groups nodes into domains, sub-domains, types and entities. Folder names are poor concept
names (`Gh/Core` may be the rules engine). The repository's `.kgraph-ontology` file names groups
by concept; k-graph applies it deterministically.

1. Run `k-graph-ontology <graph> --brief`: the folders, what they hold and a few names in each.
2. Read the project's top-level documents (README, design docs) so the names match how the team
   speaks about the project.
3. Write `.kgraph-ontology` at the repository root, one rule per line:
   `Domain > Sub-domain: regular-expression` or `Domain: regular-expression`. The regular
   expression is searched in repository-relative paths and the first matching line places a file.
   Put specific rules first. Include tests with the code they test.
4. Run `k-graph-ontology <graph> --rules .kgraph-ontology` and check the groups. Every large group
   should have a concept name; a file no rule matches is still grouped automatically.
5. Adjust until the top-level domains read like a map of the project. The memory bank regroups as
   soon as the file changes.
