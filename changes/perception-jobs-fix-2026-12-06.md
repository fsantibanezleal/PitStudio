- Perception inference: D-FINE-S and D-FINE-S-U checkpoints load into a model with their own decoder width after D-FINE-N was
  built in the same process (the upstream YAML loader shared one dict between builds); a missing checkpoint stops the job with its path.
- RF-DETR-Seg-N training: the dataset staging is idempotent, so a rerun after a failed run (hard links or copies in place) succeeds
  and never touches the source frames.
