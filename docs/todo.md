# To do / to think about

- **Speeches about the voted measure.** `speeches.mentioned_measure_ids` is null in every
  row, so `make-dataset` can only pick a senator's most recent speeches, which are often
  about something else. If the speeches part filled it (e.g. "H.R. 815" → `118-hr-815`),
  we could prefer speeches about the measure being voted on and fill up with recent ones.

- **Nested random groups.** For G2, a group of 10 should be part of the group of 50 built
  with the same seed and filters, so only the group size changes. `--random` already
  picks this way (shuffle the sorted pool with the seed, take the first N); still to
  decide: what to do with senators who have no test votes, and how G2 scores the groups.

- **"Political positions" section of the bio.** Bios are cut to their first N characters,
  so we may miss important information. On Wikipedia about 88% of senators (154 of 176)
  have a "Political positions" section in at least one version, which may carry a strong
  signal. Maybe use that section when it's there and fall back to the first N characters
  when it's not.
