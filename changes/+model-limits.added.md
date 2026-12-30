**Paid models can have a hard limit that no call gets past.** Turn on `models.limits`, list the models you allow with
their prices, and run `python -m sentient limits-init` once. Sentient then sets aside the most a call could cost before
it sends it, for chats, tasks, retries and background work together, and sends nothing when a limit is reached, a model
isn't listed or the ledger can't be read.
