import os, pickle, threading
import faiss
import numpy as np
from langchain_community.vectorstores import FAISS
# from langchain.docstore.document import Document
# from langchain.text_splitter import RecursiveCharacterTextSplitter
from langchain.embeddings.base import Embeddings
from .shared_resources import get_openai_client, get_embeddings
from dotenv import load_dotenv
from functools import lru_cache

from langchain_classic.chains import LLMChain, RetrievalQA
from langchain_classic.prompts import PromptTemplate
from langchain_classic.docstore.document import Document
from langchain_classic.text_splitter import RecursiveCharacterTextSplitter
from langchain_classic.schema import BaseMessage, HumanMessage, AIMessage
from langchain_classic.memory import ConversationSummaryMemory

load_dotenv()

EMBEDDING_DEPLOYMENT = "text-embedding-3-large"
VECTORSTORE_PATH = "data/Embeddings"
OPENAI_API_KEY = os.getenv("AZURE_OPENAI_API_KEY")
BASE_URL = "https://modana-customer-05.openai.azure.com/"
EMBEDDING_MODEL = "text-embedding-3-large"
# LLM_MODEL removed - using get_default_model() from shared_resources
persist_directory = r"backend\data\Embeddings\faiss_index3.bin"  # File to save FAISS index
ids_map_file = r"backend/data/Embeddings/faiss_ids_map3.pkl"  # File to save IDs map
EMBEDDING_DIMENSION = 3072
EMBEDDING_BATCH_SIZE = 100


@lru_cache(maxsize=1)
def _client_openai():
    return get_openai_client()

# === In-memory FAISS state (thread-safe) ===
_INDEX_LOCK = threading.Lock()
index = None            # faiss.Index
ids_map = {}            # int -> {"document": str, "meta": {...}}
next_id = 0             # running counter

def load_existing_index() -> bool:
    """Lazy-load persisted FAISS index + ids map into memory.

    Returns True if existing artifacts loaded, else False (fresh state).
    Thread-safe; multiple concurrent calls will only load once.
    """
    global index, ids_map, next_id
    with _INDEX_LOCK:
        if index is not None and ids_map:
            return True  # already loaded
        # Always ensure an index object exists
        if index is None:
            index = faiss.IndexFlatL2(EMBEDDING_DIMENSION)
        if os.path.exists(persist_directory) and os.path.exists(ids_map_file):
            try:
                print(f"Loading existing FAISS index from {persist_directory}...")
                index = faiss.read_index(persist_directory)
                print(f"Loading existing IDs map from {ids_map_file}...")
                with open(ids_map_file, "rb") as f:
                    ids_map = pickle.load(f)
                next_id = len(ids_map)
                print("Existing FAISS index and IDs map loaded.")
                return True
            except Exception as e:
                print(f"⚠️ Failed loading persisted FAISS index, starting fresh: {e}")
                ids_map = {}
                next_id = 0
        else:
            print("No existing FAISS index or IDs map found. Will create new ones.")
            ids_map = {}
            next_id = 0
        return False
    
def retrieve_relevant_information(query: str, n_results: int = 6, embedding_model_name: str = EMBEDDING_MODEL):
    """Return up to n_results raw document strings most similar to query.

    Uses centralized OpenAI client to create embedding; ensures index loaded.
    Robust to missing index (returns empty) and catches provider/FAISS errors.
    """
    global index, ids_map
    try:
        if index is None or not ids_map:
            load_existing_index()
        if index is None or index.ntotal == 0:
            print("⚠️ FAISS index empty; returning no contexts")
            return []
        # Generate query embedding
        print(f"Generating embedding for query: {query}")
        query_embedding_response = _client_openai().embeddings.create(input=[query], model=embedding_model_name)
        query_embedding = np.array(query_embedding_response.data[0].embedding, dtype="float32").reshape(1, -1)
        D, I = index.search(query_embedding, k=min(n_results, max(1, index.ntotal)))
        contexts: list[str] = []
        for idx in I[0]:
            if idx in ids_map:
                contexts.append(ids_map[idx]["document"])
        return contexts
    except Exception as e:
        print(f"Error during retrieval with OpenAI embeddings or FAISS: {e}")
        return []

def add_documents(texts: list[str], metadatas: list[dict] | None = None, batch: int = EMBEDDING_BATCH_SIZE):
    """Add new documents to in-memory FAISS index & persist.

    Args:
        texts: list of raw document strings
        metadatas: optional metadata dicts parallel to texts
        batch: embedding batch size
    """
    global index, ids_map, next_id
    if not texts:
        return 0
    load_existing_index()
    embs_client = _client_openai()
    added = 0
    try:
        for start in range(0, len(texts), batch):
            chunk = texts[start:start+batch]
            resp = embs_client.embeddings.create(input=chunk, model=EMBEDDING_MODEL)
            vectors = [np.array(d.embedding, dtype="float32") for d in resp.data]
            mat = np.vstack(vectors)
            with _INDEX_LOCK:
                index.add(mat)
                for i, text in enumerate(chunk):
                    ids_map[next_id] = {"document": text, "meta": (metadatas or [{}]*len(texts))[start+i]}
                    next_id += 1
                    added += 1
        # Persist
        with _INDEX_LOCK:
            faiss.write_index(index, persist_directory)
            with open(ids_map_file, "wb") as f:
                pickle.dump(ids_map, f)
    except Exception as e:
        print(f"⚠️ Failed adding documents to FAISS index: {e}")
    return added