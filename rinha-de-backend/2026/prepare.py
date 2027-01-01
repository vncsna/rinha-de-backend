"""Convert the official reference archive to compact memory-mappable arrays."""
import gzip
from pathlib import Path
import ijson
import numpy as np

root = Path(__file__).parent / "data"
archive = root / "references.json.gz"
with gzip.open(archive, "rb") as source:
    count = sum(1 for _ in ijson.items(source, "item", use_float=True))
if count < 5:
    raise ValueError(f"At least five references required, got {count}")

vectors = np.lib.format.open_memmap(root / "vectors.npy", mode="w+", dtype="int16", shape=(count, 14))
labels = np.lib.format.open_memmap(root / "labels.npy", mode="w+", dtype="uint8", shape=(count,))
with gzip.open(archive, "rb") as source:
    for n, item in enumerate(ijson.items(source, "item", use_float=True)):
        vector = np.asarray(item["vector"])
        if vector.shape != (14,):
            raise ValueError(f"Invalid vector at index {n}")
        vectors[n] = np.rint(vector * 10000).astype("int16")
        labels[n] = item["label"] == "fraud"
vectors.flush()
labels.flush()
print(f"Prepared {count} reference vectors")
