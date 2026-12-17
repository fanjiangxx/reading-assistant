"""A pre-provisioned Chroma collection shared by immutable private generations."""

from copy import deepcopy
from math import isfinite

from catalog_versions import canonical, vector_id
from job_state import Pending, digest


class GenerationIndex:
    def __init__(self, client, name, collection_id, embeddings, signature: str, dimension: int):
        if not signature.strip() or dimension < 1:
            raise ValueError("嵌入配置无效")
        collection = client.get_collection(name=name, embedding_function=None)
        if str(collection.id) != collection_id or collection.name != name:
            raise Pending
        self._client = client
        self._signature = signature
        self.collection = collection
        self.embeddings = embeddings
        self.dimension = dimension
        self.signature = digest(canonical([signature, dimension, collection_id]))
        self.batch = client.get_max_batch_size()
        if self.batch < 1:
            raise Pending

    def reopen(self):
        return GenerationIndex(self._client, self.collection.name, str(self.collection.id), self.embeddings,
                               self._signature, self.dimension)

    def get(self, generation):
        return self.collection.get(
            where={"generation": generation}, include=["documents", "metadatas", "embeddings"]
        )

    def add(self, candidate, chunks):
        generation = candidate.generation
        doc_id = candidate.request.doc_id
        if self.collection.get(where={"generation": generation}, include=[])["ids"]:
            raise Pending
        texts = [c["text"] for c in chunks]
        ids = [vector_id(generation, doc_id, c["id"]) for c in chunks]
        if not ids or len(ids) != len(set(ids)) or any(c["doc_id"] != doc_id for c in chunks):
            raise ValueError("无效切块")
        metas = [dict(doc_id=doc_id, generation=generation, page=c["page"], logical_id=c["id"]) for c in chunks]
        vectors = dict(ids=ids, documents=texts, metadatas=metas, embeddings=[])
        for i in range(0, len(ids), self.batch):
            span = slice(i, i + self.batch)
            values = self.embeddings.embed_documents(texts[span])
            if len(values) != len(ids[span]) or any(
                len(v) != self.dimension or not all(map(isfinite, v)) for v in values
            ):
                raise Pending
            vectors["embeddings"].extend(values)
            self.collection.add(**{k: deepcopy(v[span]) for k, v in vectors.items()})
        return vectors

    def query(self, embedding, count: int, allowed: dict[str, str]):
        if not allowed or count < 1:
            return []
        if len(embedding) != self.dimension or not all(map(isfinite, embedding)):
            raise Pending
        hits = self.collection.query(
            query_embeddings=[embedding], n_results=count, where={"generation": {"$in": list(allowed)}},
            include=["documents", "metadatas", "distances"],
        )
        result = []
        for key, meta, text, distance in zip(
            hits["ids"][0], hits["metadatas"][0], hits["documents"][0], hits["distances"][0], strict=True
        ):
            gen, doc, logical = meta["generation"], meta["doc_id"], meta["logical_id"]
            if doc != allowed.get(gen) or key != vector_id(gen, doc, logical):
                raise Pending
            result.append(dict(physical=key, id=logical, doc_id=doc, page=meta["page"], text=text,
                               distance=float(distance)))
        return result
