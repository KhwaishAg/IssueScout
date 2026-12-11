"""A stratified sample of a split, for when running all of it costs too much.

Each repository keeps its share of the split (django is 38% of the test split, so it is
38% of the sample) and every repository keeps at least one instance. The draw uses a
fixed seed, so the same sample size always gives the same instances.
"""

import random
from collections import defaultdict
from collections.abc import Sequence

from issuescout.evaluation.swebench import EvalInstance

SEED = 20261211


def stratified_sample(
    instances: Sequence[EvalInstance], size: int, seed: int = SEED
) -> list[EvalInstance]:
    by_repo: dict[str, list[EvalInstance]] = defaultdict(list)
    for inst in sorted(instances, key=lambda i: i.instance_id):
        by_repo[inst.repo].append(inst)
    if not len(by_repo) <= size <= len(instances):
        raise ValueError(f"sample size must be between {len(by_repo)} and {len(instances)}")

    # Largest-remainder rounding: whole shares first, then the biggest fractions.
    shares = {repo: size * len(items) / len(instances) for repo, items in by_repo.items()}
    take = {repo: max(1, int(share)) for repo, share in shares.items()}
    by_fraction = sorted(shares, key=lambda r: (-(shares[r] - int(shares[r])), r))
    while sum(take.values()) < size:
        for repo in by_fraction:
            if sum(take.values()) < size and take[repo] < len(by_repo[repo]):
                take[repo] += 1
    while sum(take.values()) > size:  # the "at least one" rule can overshoot
        biggest = max(take, key=lambda r: (take[r], r))
        take[biggest] -= 1

    rng = random.Random(seed)
    return [inst for repo in sorted(by_repo) for inst in rng.sample(by_repo[repo], take[repo])]
