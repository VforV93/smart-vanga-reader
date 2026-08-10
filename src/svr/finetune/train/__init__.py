"""magiv3 LoRA fine-tune on our prepared Manga109-s + MS92 corpus.

Design in one paragraph: we don't touch magiv3's base weights. New
special tokens (``<balloon>``, ``<sfx>``, ``<face>``) are registered
in the tokenizer, the embedding matrix is resized, and a LoRA adapter
is attached to the language model's attention projections. Training
teaches the adapter to emit the new target string format for our six
classes ``{panel, text, balloon, sfx, character, face}``. Tails are
deliberately dropped from the training prompt: because base weights
stay frozen, toggling the adapter off at inference restores magiv3's
original ``panel/text/character/tail`` behaviour verbatim.
"""
