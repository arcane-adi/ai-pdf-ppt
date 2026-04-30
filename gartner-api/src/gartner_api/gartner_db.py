import os
import gc
import json
from pathlib import Path
from typing import List, Dict, Any, Optional, Iterator
from datetime import datetime
import fitz  # PyMuPDF
from PIL import Image
import io
import pytesseract
from langchain_classic.text_splitter import RecursiveCharacterTextSplitter
from langchain_classic.schema import Document
from langchain_community.vectorstores import FAISS
from langchain_openai import AzureOpenAIEmbeddings
try:
   from .shared_resources import get_embeddings, EMBED_DEPLOYMENT, global_cached
   from .gcp_test import get_bucket
except ImportError:
   from shared_resources import get_embeddings, EMBED_DEPLOYMENT, global_cached
   from gcp_test import get_bucket
import hashlib
from concurrent.futures import ThreadPoolExecutor, as_completed
import threading
from tqdm import tqdm
from dotenv import load_dotenv
import tempfile

load_dotenv()

# GCS Configuration
FAISS_FOLDER_PATH = "faiss_gartner_index"
GARTNER_YEAR_FOLDERS = {
    "2023": "G2023",
    "2024": "G2024",
    "2025": "G2025",
}

# Local Configuration
FAISS_STORE_PATH = "faiss_gartner_index"
FAISS_LOCAL_CACHE_PATH = os.getenv("FAISS_LOCAL_CACHE_PATH", "faiss_gartner_local_cache")
JSON_OUTPUT_PATH = "gartner_documents.json"
CHUNK_SIZE = 1000
CHUNK_OVERLAP = 300

# Thread pool configuration
MAX_WORKERS = int(os.getenv("GARTNER_MAX_WORKERS", min(32, (os.cpu_count() or 4) * 4)))
PAGE_WORKERS = int(os.getenv("GARTNER_PAGE_WORKERS", min(16, (os.cpu_count() or 4) * 2)))

# OCR Configuration - IMPORTANT: OCR is EXPENSIVE and SLOW
# Only enable during initial indexing if PDFs have images/scanned content
# For best performance, pre-process PDFs with text extraction before indexing
ENABLE_OCR_DURING_INDEXING = os.getenv("ENABLE_OCR_DURING_INDEXING", "false").lower() == "true"


# -----------------------------------------------------------------------------------
# Azure File Share Helpers
# -----------------------------------------------------------------------------------

def _load_faiss_from_local_cache() -> Optional[FAISS]:
    """Try loading FAISS from local disk cache (instant, no network)."""
    try:
        if not os.path.exists(FAISS_LOCAL_CACHE_PATH):
            return None
        # Check that required FAISS files exist
        required_files = ["index.faiss", "index.pkl"]
        for fname in required_files:
            if not os.path.exists(os.path.join(FAISS_LOCAL_CACHE_PATH, fname)):
                return None
        embeddings = get_embeddings()
        vectorstore = FAISS.load_local(
            FAISS_LOCAL_CACHE_PATH, embeddings, allow_dangerous_deserialization=True
        )
        print(f"⚡ FAISS vectorstore loaded from local cache ({FAISS_LOCAL_CACHE_PATH})")
        return vectorstore
    except Exception as e:
        print(f"⚠️ Local FAISS cache load failed: {e}")
        return None


def _download_faiss_from_azure_to_local() -> Optional[str]:
    """Download FAISS files from Azure Blob Storage and persist to local disk cache.
    Returns the local cache path on success, None on failure."""
    try:
        container = get_bucket()
        os.makedirs(FAISS_LOCAL_CACHE_PATH, exist_ok=True)

        prefix = FAISS_FOLDER_PATH + "/"
        blobs = list(container.list_blobs(name_starts_with=prefix))
        if not blobs:
            print(f"❌ No FAISS files found in {container.container_name}/{prefix}")
            return None

        print(f"📥 Downloading FAISS files from Azure Blob Storage → {FAISS_LOCAL_CACHE_PATH} ...")
        for blob_item in blobs:
            # Extract just the filename (strip the prefix)
            filename = blob_item.name[len(prefix):]
            if not filename or filename.endswith("/"):
                continue

            blob_client = container.get_blob_client(blob_item.name)
            file_bytes = blob_client.download_blob().readall()
            local_path = os.path.join(FAISS_LOCAL_CACHE_PATH, filename)
            tmp_path = local_path + ".tmp"
            with open(tmp_path, "wb") as f:
                f.write(file_bytes)
            os.replace(tmp_path, local_path)

        print(f"✅ FAISS files persisted to {FAISS_LOCAL_CACHE_PATH}")
        return FAISS_LOCAL_CACHE_PATH
    except Exception as e:
        print(f"❌ Error downloading FAISS from Azure Blob Storage: {e}")
        return None


@global_cached(ttl_minutes=480)  # 8 hours – FAISS index rarely changes
def load_faiss_from_azure() -> Optional[FAISS]:
    """Load FAISS vectorstore with local-first strategy.

    1. Try local disk cache (instant, no network).
    2. If missing, download from Azure and persist locally.
    3. Return the loaded vectorstore (cached in memory for 8 hours).
    """
    # Step 1: Try local cache first (< 1 second)
    vs = _load_faiss_from_local_cache()
    if vs is not None:
        return vs

    # Step 2: Download from Azure and persist locally
    cache_path = _download_faiss_from_azure_to_local()
    if cache_path is None:
        return None

    # Step 3: Load from the freshly downloaded local cache
    vs = _load_faiss_from_local_cache()
    if vs is not None:
        return vs

    # Fallback: load directly from temp dir (should not reach here)
    try:
        embeddings = get_embeddings()
        return FAISS.load_local(
            cache_path, embeddings, allow_dangerous_deserialization=True
        )
    except Exception as e:
        print(f"❌ Error loading FAISS: {e}")
        return None


def iter_pdfs_from_azure() -> Iterator[tuple[str, str, bytes]]:
    """Stream PDFs from Azure Blob Storage one at a time.

    Memory-safe alternative to `list_pdfs_from_azure()`: yields each
    (filename, year, bytes) tuple and lets the caller drop the bytes before
    the next download. This avoids holding hundreds of PDFs (potentially
    multiple GB) in RAM simultaneously during indexing.
    """
    try:
        container = get_bucket()
    except Exception as e:
        print(f"❌ Error connecting to Azure Blob Storage: {e}")
        return

    for year, folder_name in GARTNER_YEAR_FOLDERS.items():
        print(f"📁 Scanning {folder_name} (Year: {year})...")
        prefix = f"{folder_name}/"
        try:
            # list_blobs returns a lazy iterator already — don't materialize it.
            blobs = container.list_blobs(name_starts_with=prefix)
            year_count = 0
            for blob_item in blobs:
                if not blob_item.name.lower().endswith(".pdf"):
                    continue
                filename = blob_item.name[len(prefix):]
                if not filename:
                    continue
                try:
                    blob_client = container.get_blob_client(blob_item.name)
                    file_bytes = blob_client.download_blob().readall()
                    yield (filename, year, file_bytes)
                    # Hint to the GC that the downloaded bytes may be reclaimed
                    # once the caller is done with them.
                    del file_bytes
                    year_count += 1
                    print(f"  ✓ {filename}")
                except Exception as e:
                    print(f"  ⚠️  Failed to download {blob_item.name}: {e}")
            print(f"  Found {year_count} PDFs in {year}")
        except Exception as e:
            print(f"  ⚠️  Could not access {folder_name}: {e}")


def list_pdfs_from_azure() -> List[tuple[str, str, bytes]]:
    """List and download all PDFs from Azure Blob Storage by year.

    WARNING: Holds every PDF in memory at once. Prefer `iter_pdfs_from_azure()`
    for large corpora (100+ PDFs). Retained for backwards compatibility with
    callers that expect an eager list.
    """
    print("list_pdfs function calling")
    pdfs: List[tuple[str, str, bytes]] = []
    try:
        for item in iter_pdfs_from_azure():
            pdfs.append(item)
        print(f"\n📊 Total PDFs found: {len(pdfs)}")
    except Exception as e:
        print(f"❌ Error listing PDFs from Azure Blob Storage: {e}")
    return pdfs


def get_cached_gartner_vectorstore() -> Optional[FAISS]:
    """Get cached FAISS vectorstore from Azure File Share.
    This function is used by other modules like GartnerChat.py
    """
    return load_faiss_from_azure()


class PDFProcessor:
    """Processes PDFs with OCR, extracts text, images, tables, and metadata."""
   
    def __init__(self, pdf_bytes: bytes, filename: str, year: str):
        """Initialize with PDF bytes from Azure File Share"""
        self.pdf_bytes = pdf_bytes
        self.filename = filename
        self.year = year
        self.doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        self._lock = threading.Lock()
       
    def extract_metadata(self) -> Dict[str, Any]:
        """Extract PDF metadata."""
        metadata = self.doc.metadata
       
        return {
            "filename": self.filename,
            "filepath": f"{GARTNER_YEAR_FOLDERS.get(self.year, 'unknown')}/{self.filename}",
            "year": self.year,
            "title": metadata.get("title", ""),
            "author": metadata.get("author", ""),
            "subject": metadata.get("subject", ""),
            "keywords": metadata.get("keywords", ""),
            "creator": metadata.get("creator", ""),
            "producer": metadata.get("producer", ""),
            "creation_date": metadata.get("creationDate", ""),
            "mod_date": metadata.get("modDate", ""),
            "total_pages": len(self.doc),
            "processed_date": datetime.now().isoformat(),
            "source": "Azure Blob Storage"
        }
    
    def extract_text_from_page(self, page_num: int) -> str:
        """Extract text from a specific page using native extraction (OCR optional)."""
        with self._lock:
            page = self.doc[page_num]
            
            # Try native text extraction first
            text = page.get_text()
            
            # OCR fallback only if explicitly enabled (SLOW - use only during initial indexing)
            if ENABLE_OCR_DURING_INDEXING and len(text.strip()) < 50:
                try:
                    pix = page.get_pixmap(matrix=fitz.Matrix(1.5, 1.5))  # Reduced from 2x to 1.5x
                    img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                    ocr_text = pytesseract.image_to_string(img)
                    if len(ocr_text.strip()) > len(text.strip()):
                        text = ocr_text
                except Exception as e:
                    print(f"⚠️ OCR failed for page {page_num + 1}: {e}")
        
        return text
    
    def extract_images(self, page_num: int) -> List[Dict[str, Any]]:
        """Extract images from a page with optional OCR."""
        images = []
        
        # Skip image extraction if OCR is disabled (significant performance improvement)
        if not ENABLE_OCR_DURING_INDEXING:
            return images
        
        with self._lock:
            page = self.doc[page_num]
            image_list = page.get_images()
            
            image_data_list = []
            for img_index, img_info in enumerate(image_list):
                xref = img_info[0]
                base_image = self.doc.extract_image(xref)
                image_data_list.append((img_index, base_image))
        
        # OCR processing can happen outside the lock
        for img_index, base_image in image_data_list:
            image_bytes = base_image["image"]
            
            try:
                # Convert to PIL Image
                image = Image.open(io.BytesIO(image_bytes))
                
                # OCR on image (only if enabled)
                ocr_text = pytesseract.image_to_string(image)
                
                images.append({
                    "page": page_num + 1,
                    "index": img_index,
                    "format": base_image["ext"],
                    "width": base_image["width"],
                    "height": base_image["height"],
                    "ocr_text": ocr_text,
                    "size_bytes": len(image_bytes)
                })
            except Exception as e:
                print(f"⚠️  Error processing image {img_index} on page {page_num + 1}: {e}")
        
        return images
    
    def extract_tables(self, page_num: int) -> List[Dict[str, Any]]:
        """Extract tables from a page."""
        tables = []
        
        with self._lock:
            page = self.doc[page_num]
            
            # Get all table-like structures
            tabs = page.find_tables()
            
            for table_index, tab in enumerate(tabs.tables):
                try:
                    table_data = tab.extract()
                    table_text = "\n".join(["\t".join([str(cell) for cell in row]) for row in table_data])
                    
                    tables.append({
                        "page": page_num + 1,
                        "index": table_index,
                        "rows": len(table_data),
                        "columns": len(table_data[0]) if table_data else 0,
                        "content": table_text,
                        "raw_data": table_data
                    })
                except Exception as e:
                    print(f"⚠️  Error extracting table {table_index} on page {page_num + 1}: {e}")
        
        return tables
    
    def process_single_page(self, page_num: int) -> Dict[str, Any]:
        """Process a single page - designed for parallel execution."""
        try:
            page_data = {
                "page_number": page_num + 1,
                "text": self.extract_text_from_page(page_num),
                "images": self.extract_images(page_num),
                "tables": self.extract_tables(page_num)
            }
            return page_data
        except Exception as e:
            print(f"❌ Error processing page {page_num + 1} of {self.filename}: {e}")
            return {
                "page_number": page_num + 1,
                "text": "",
                "images": [],
                "tables": [],
                "error": str(e)
            }
    
    def process_all_pages(self) -> List[Dict[str, Any]]:
        """Process all pages with parallel execution."""
        total_pages = len(self.doc)
        pages_data = [None] * total_pages
        
        print(f"📄 Processing {self.filename} ({self.year}) - {total_pages} pages with {PAGE_WORKERS} workers...")
        
        # Use ThreadPoolExecutor for parallel page processing
        with ThreadPoolExecutor(max_workers=PAGE_WORKERS) as executor:
            # Submit all page processing tasks
            future_to_page = {
                executor.submit(self.process_single_page, page_num): page_num
                for page_num in range(total_pages)
            }
            
            # Process completed tasks with progress bar
            with tqdm(total=total_pages, desc=f"  Pages", unit="page") as pbar:
                for future in as_completed(future_to_page):
                    page_num = future_to_page[future]
                    try:
                        page_data = future.result()
                        pages_data[page_num] = page_data
                    except Exception as e:
                        print(f"❌ Exception in page {page_num + 1}: {e}")
                        pages_data[page_num] = {
                            "page_number": page_num + 1,
                            "text": "",
                            "images": [],
                            "tables": [],
                            "error": str(e)
                        }
                    pbar.update(1)
        
        return pages_data
    
    def close(self):
        """Close the PDF document and free native buffers."""
        try:
            if self.doc is not None:
                self.doc.close()
        except Exception:
            pass
        self.doc = None
        # Drop the large pdf bytes so the GC can reclaim them immediately
        self.pdf_bytes = b""

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
        return False


class RAGPipeline:
    """Complete RAG pipeline for Gartner PDFs from Azure Blob Storage with parallel processing and year-based organization."""
    
    def __init__(self):
        """Initialize RAG pipeline"""
        self.embeddings = get_embeddings()
        self.text_splitter = RecursiveCharacterTextSplitter(
            chunk_size=CHUNK_SIZE,
            chunk_overlap=CHUNK_OVERLAP,
            length_function=len,
            separators=["\n\n", "\n", ". ", " ", ""]
        )
        self.all_documents = []
        self._lock = threading.Lock()
        
    def get_pdf_files(self) -> List[tuple[str, str, bytes]]:
        """Get all PDF files from Azure Blob Storage by year metadata.
        Returns list of (filename, year, file_bytes)
        """
        print("function calling inside get_pdf_files")
        return list_pdfs_from_azure()
    
    def create_document_id(self, content: str, metadata: Dict) -> str:
        """Create unique document ID including year."""
        id_string = f"{metadata.get('year', '')}_{metadata.get('filename', '')}_{metadata.get('page_number', '')}_{content[:100]}"
        return hashlib.md5(id_string.encode()).hexdigest()
    
    def process_pdf(self, filename: str, year: str, pdf_bytes: bytes) -> List[Document]:
        """Process a single PDF from Azure Blob Storage and create documents with year metadata.

        Uses a context manager so the underlying fitz.Document and raw PDF
        bytes are always released, even if page processing raises.
        """
        with PDFProcessor(pdf_bytes, filename, year) as processor:
            base_metadata = processor.extract_metadata()
            pages_data = processor.process_all_pages()
        
        documents = []
        
        for page_data in pages_data:
            if page_data is None:
                continue
                
            page_num = page_data["page_number"]
            
            # Process main text
            if page_data["text"].strip():
                chunks = self.text_splitter.split_text(page_data["text"])
                
                for chunk_index, chunk in enumerate(chunks):
                    metadata = {
                        **base_metadata,
                        "page_number": page_num,
                        "chunk_index": chunk_index,
                        "content_type": "text",
                        "has_images": len(page_data["images"]) > 0,
                        "has_tables": len(page_data["tables"]) > 0,
                        "image_count": len(page_data["images"]),
                        "table_count": len(page_data["tables"])
                    }
                    
                    doc = Document(
                        page_content=chunk,
                        metadata=metadata
                    )
                    doc.metadata["doc_id"] = self.create_document_id(chunk, metadata)
                    documents.append(doc)
            
            # Process images with OCR text
            for image_data in page_data["images"]:
                if image_data["ocr_text"].strip():
                    metadata = {
                        **base_metadata,
                        "page_number": page_num,
                        "content_type": "image",
                        "image_index": image_data["index"],
                        "image_format": image_data["format"],
                        "image_dimensions": f"{image_data['width']}x{image_data['height']}"
                    }
                    
                    doc = Document(
                        page_content=f"[Image OCR Text]\n{image_data['ocr_text']}",
                        metadata=metadata
                    )
                    doc.metadata["doc_id"] = self.create_document_id(image_data["ocr_text"], metadata)
                    documents.append(doc)
            
            # Process tables
            for table_data in page_data["tables"]:
                if table_data["content"].strip():
                    metadata = {
                        **base_metadata,
                        "page_number": page_num,
                        "content_type": "table",
                        "table_index": table_data["index"],
                        "table_rows": table_data["rows"],
                        "table_columns": table_data["columns"]
                    }
                    
                    doc = Document(
                        page_content=f"[Table Data]\n{table_data['content']}",
                        metadata=metadata
                    )
                    doc.metadata["doc_id"] = self.create_document_id(table_data["content"], metadata)
                    documents.append(doc)
        
        return documents
    
    def process_single_pdf_wrapper(self, pdf_info: tuple[str, str, bytes]) -> tuple[str, str, List[Document]]:
        """Wrapper for parallel PDF processing with year info."""
        filename, year, pdf_bytes = pdf_info
        try:
            documents = self.process_pdf(filename, year, pdf_bytes)
            return (filename, year, documents)
        except Exception as e:
            print(f"❌ Error processing {filename} ({year}): {e}")
            return (filename, year, [])
    
    def process_all_pdfs(self) -> List[Document]:
        """Process all PDFs in all year folders with parallel execution."""
        pdf_files = self.get_pdf_files()
        all_documents = []
        
        print(f"\n{'='*60}")
        print(f"🚀 Processing {len(pdf_files)} PDFs with {MAX_WORKERS} workers")
        print(f"{'='*60}\n")
        
        # Use ThreadPoolExecutor for parallel PDF processing
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
            # Submit all PDF processing tasks
            future_to_pdf = {
                executor.submit(self.process_single_pdf_wrapper, pdf_info): pdf_info
                for pdf_info in pdf_files
            }
            
            # Process completed tasks with progress bar
            with tqdm(total=len(pdf_files), desc="PDFs", unit="file") as pbar:
                for future in as_completed(future_to_pdf):
                    pdf_info = future_to_pdf[future]
                    filename, year = pdf_info[0], pdf_info[1]
                    try:
                        filename, year, documents = future.result()
                        
                        with self._lock:
                            all_documents.extend(documents)
                        
                        print(f"✅ {filename} ({year}): {len(documents)} documents")
                    except Exception as e:
                        print(f"❌ Exception processing {filename} ({year}): {e}")
                    
                    pbar.update(1)
        
        self.all_documents = all_documents
        
        # Print year-wise summary
        year_counts = {}
        for doc in all_documents:
            year = doc.metadata.get("year", "unknown")
            year_counts[year] = year_counts.get(year, 0) + 1
        
        print(f"\n{'='*60}")
        print("📊 Year-wise Document Summary:")
        for year in sorted(year_counts.keys()):
            print(f"  {year}: {year_counts[year]} documents")
        print(f"{'='*60}")
        
        return all_documents
    
    def save_documents_to_json(self, output_path: str):
        """Save all documents to JSON for reference."""
        documents_json = []
        
        print(f"\n💾 Saving {len(self.all_documents)} documents to JSON...")
        
        for doc in tqdm(self.all_documents, desc="Serializing", unit="doc"):
            documents_json.append({
                "doc_id": doc.metadata.get("doc_id"),
                "content": doc.page_content,
                "metadata": doc.metadata
            })
        
        with open(output_path, 'w', encoding='utf-8') as f:
            json.dump(documents_json, f, indent=2, ensure_ascii=False)
        
        print(f"✅ Saved to {output_path}")
    
    def create_faiss_vectorstore(self, store_path: str) -> FAISS:
        """Create and save FAISS vectorstore with batch processing."""
        if not self.all_documents:
            raise ValueError("No documents to process. Run process_all_pdfs() first.")
        
        print(f"\n{'='*60}")
        print(f"🔍 Creating FAISS vectorstore with {len(self.all_documents)} documents...")
        print(f"{'='*60}")
        
        # Process in batches for better memory management
        batch_size = 1000
        total_batches = (len(self.all_documents) + batch_size - 1) // batch_size
        
        vectorstore = None
        
        with tqdm(total=len(self.all_documents), desc="Embedding", unit="doc") as pbar:
            for i in range(0, len(self.all_documents), batch_size):
                batch = self.all_documents[i:i + batch_size]
                batch_num = i // batch_size + 1
                
                print(f"  Processing batch {batch_num}/{total_batches} ({len(batch)} docs)...")
                
                if vectorstore is None:
                    # Create initial vectorstore
                    vectorstore = FAISS.from_documents(
                        documents=batch,
                        embedding=self.embeddings
                    )
                else:
                    # Add to existing vectorstore
                    batch_store = FAISS.from_documents(
                        documents=batch,
                        embedding=self.embeddings
                    )
                    vectorstore.merge_from(batch_store)
                
                pbar.update(len(batch))
        
        # Save to disk
        print(f"\n💾 Saving FAISS index to {store_path}...")
        vectorstore.save_local(store_path)
        print(f"✅ FAISS vectorstore saved")
        
        return vectorstore
    
    def run_pipeline(self):
        """Run the complete RAG pipeline with parallel processing from Azure Blob Storage."""
        start_time = datetime.now()
        
        print(f"\n{'#'*60}")
        print("🚀 Starting Gartner RAG Pipeline (Azure Blob Storage)")
        print(f"{'#'*60}")
        print(f"Years: {', '.join(sorted(GARTNER_YEAR_FOLDERS.keys()))}")
        print(f"Azure Container: {os.getenv('AZURE_STORAGE_CONTAINER_NAME', 'saarthi-datafiles')}")
        print(f"Embedding model: {EMBED_DEPLOYMENT}")
        print(f"Chunk size: {CHUNK_SIZE}, Overlap: {CHUNK_OVERLAP}")
        print(f"PDF Workers: {MAX_WORKERS}, Page Workers: {PAGE_WORKERS}")
        print(f"CPU Count: {os.cpu_count()}")
        
        # Process all PDFs
        documents = self.process_all_pdfs()
        print(f"\n📊 Total documents created: {len(documents)}")
        
        # Save to JSON
        self.save_documents_to_json(JSON_OUTPUT_PATH)
        
        # Create vectorstore
        vectorstore = self.create_faiss_vectorstore(FAISS_STORE_PATH)
        
        end_time = datetime.now()
        duration = (end_time - start_time).total_seconds()
        
        print(f"\n{'#'*60}")
        print("✅ RAG Pipeline Complete!")
        print(f"{'#'*60}")
        print(f"Documents JSON: {JSON_OUTPUT_PATH}")
        print(f"FAISS Index: {FAISS_STORE_PATH}")
        print(f"Total chunks: {len(documents)}")
        print(f"⏱️  Total time: {duration:.2f} seconds ({duration/60:.2f} minutes)")
        print(f"⚡ Average: {len(documents)/duration:.2f} docs/sec")
        
        return vectorstore


def main():
    """Main execution function - loads data from Azure Blob Storage."""
    container_name = os.getenv("AZURE_STORAGE_CONTAINER_NAME", "saarthi-datafiles")
    print(f"✅ Azure Blob container configured: {container_name}")
    print(f"📂 Gartner Folders: {list(GARTNER_YEAR_FOLDERS.values())}")
    print(f"📦 FAISS Folder: {FAISS_FOLDER_PATH}")
    
    # Run pipeline
    pipeline = RAGPipeline()
    vectorstore = pipeline.run_pipeline()
    
    # Test query with year filter (optional)
    print("\n" + "="*60)
    print("🔍 Testing vectorstore with sample query...")
    
    # Search all years
    results = vectorstore.similarity_search("What are the key trends?", k=3)
    print("\n🌍 Results from all years:")
    for i, doc in enumerate(results, 1):
        print(f"\nResult {i}:")
        print(f"Year: {doc.metadata.get('year')}")
        print(f"Source: {doc.metadata.get('filename')} (Page {doc.metadata.get('page_number')})")
        print(f"Type: {doc.metadata.get('content_type')}")
        print(f"Content: {doc.page_content[:200]}...")
    
    # Search with year filter (example)
    print("\n" + "="*60)
    print("🔍 Testing with year filter (2025)...")
    results_2025 = vectorstore.similarity_search(
        "What are the key trends?",
        k=3,
        filter={"year": "2025"}
    )
    print(f"\n📅 Results from 2025 only: {len(results_2025)} documents")


if __name__ == "__main__":
    main()