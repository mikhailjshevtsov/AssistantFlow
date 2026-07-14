"""
Vector Index for RAG.
Creates and manages embeddings using ChromaDB.
"""

from typing import Dict, List, Optional
from pathlib import Path
import chromadb
from chromadb.config import Settings
from langchain_openai import OpenAIEmbeddings
from langchain_chroma import Chroma

from config import DATA_DIR, OPENAI_API_KEY, OPENAI_BASE_URL, DOCUMENTS_DIR
from utils.logging import logger
from rag.loader import document_loader


class VectorIndex:
    """Manages vector embeddings and similarity search."""
    
    def __init__(self, persist_directory: Optional[Path] = None):
        """
        Initialize vector index.
        
        Args:
            persist_directory: Directory to persist embeddings
        """
        if persist_directory is None:
            persist_directory = DATA_DIR / "chroma_db"
        
        self.persist_directory = Path(persist_directory)
        self.persist_directory.mkdir(parents=True, exist_ok=True)
        
        # Initialize embeddings (routed through ProxyAPI/OpenAI base URL, same as the chat client)
        self.embeddings = OpenAIEmbeddings(
            openai_api_key=OPENAI_API_KEY,
            openai_api_base=OPENAI_BASE_URL
        )
        
        # Initialize or load vector store
        self.vectorstore = None
        self._load_or_create_vectorstore()
    
    def _load_or_create_vectorstore(self):
        """Load existing vectorstore or create new one."""
        try:
            # Try to load existing vectorstore
            self.vectorstore = Chroma(
                persist_directory=str(self.persist_directory),
                embedding_function=self.embeddings
            )
            logger.info("Loaded existing vector store")
        except Exception as e:
            logger.warning(f"Could not load existing vectorstore: {e}")
            # Create new vectorstore
            self.vectorstore = Chroma(
                persist_directory=str(self.persist_directory),
                embedding_function=self.embeddings
            )
            logger.info("Created new vector store")
    
    def add_documents(self, documents: List) -> None:
        """
        Add documents to the vector store.
        
        Args:
            documents: List of document chunks
        """
        try:
            if not documents:
                logger.warning("No documents to add")
                return
            
            self.vectorstore.add_documents(documents)
            logger.info(f"Added {len(documents)} documents to vector store")
            
        except Exception as e:
            logger.error(f"Error adding documents: {e}")
            raise
    
    def similarity_search(
        self,
        query: str,
        k: int = 3
    ) -> List:
        """
        Search for similar documents.
        
        Args:
            query: Search query
            k: Number of results to return
        
        Returns:
            List of relevant document chunks
        """
        try:
            results = self.vectorstore.similarity_search(query, k=k)
            logger.debug(f"Found {len(results)} similar documents")
            return results
            
        except Exception as e:
            logger.error(f"Error in similarity search: {e}")
            raise
    
    def similarity_search_with_score(
        self,
        query: str,
        k: int = 3
    ) -> List[tuple]:
        """
        Search for similar documents with relevance scores.
        
        Args:
            query: Search query
            k: Number of results to return
        
        Returns:
            List of (document, score) tuples
        """
        try:
            results = self.vectorstore.similarity_search_with_score(query, k=k)
            logger.debug(f"Found {len(results)} similar documents with scores")
            return results
            
        except Exception as e:
            logger.error(f"Error in similarity search with scores: {e}")
            raise
    
    def get_indexed_source_mtimes(self) -> Dict[str, float]:
        """
        Get the most recent 'file_mtime' recorded for each indexed source file.
        
        Returns:
            Dict mapping source filename to the file modification time it was
            indexed with. Sources indexed before this field existed are absent.
        """
        try:
            collection = self.vectorstore._collection
            result = collection.get(include=["metadatas"])
            mtimes: Dict[str, float] = {}
            
            for meta in result.get("metadatas") or []:
                if not meta:
                    continue
                source = meta.get("source")
                mtime = meta.get("file_mtime")
                if source and mtime is not None:
                    if source not in mtimes or mtime > mtimes[source]:
                        mtimes[source] = mtime
            
            return mtimes
            
        except Exception as e:
            logger.warning(f"Could not read indexed sources: {e}")
            return {}
    
    def delete_by_source(self, source: str) -> None:
        """
        Remove all chunks belonging to a given source file from the vector store.
        
        Args:
            source: Filename (as stored in chunk metadata['source'])
        """
        try:
            self.vectorstore._collection.delete(where={"source": source})
            logger.info(f"Removed existing chunks for {source}")
        except Exception as e:
            logger.warning(f"Could not remove existing chunks for {source}: {e}")
    
    def index_documents_directory(
        self,
        directory: Path = DOCUMENTS_DIR,
        force_reindex: bool = False
    ) -> int:
        """
        Index documents from a directory, skipping files that are already
        indexed and unchanged. Modified files are re-indexed (old chunks
        replaced); new files are indexed for the first time.
        
        Args:
            directory: Directory containing documents
            force_reindex: If True, clear existing index first and re-index everything
        
        Returns:
            Number of new document chunks added
        """
        try:
            # Clear existing index if requested
            if force_reindex:
                logger.info("Clearing existing index")
                self.clear_index()
            
            indexed_mtimes = {} if force_reindex else self.get_indexed_source_mtimes()
            
            supported_extensions = {".pdf", ".txt", ".md", ".docx"}
            directory = Path(directory)
            all_files = [
                f for f in directory.rglob("*")
                if f.is_file() and f.suffix.lower() in supported_extensions
            ]
            
            files_to_index = []
            for file_path in all_files:
                current_mtime = file_path.stat().st_mtime
                indexed_mtime = indexed_mtimes.get(file_path.name)
                
                if indexed_mtime is None:
                    files_to_index.append(file_path)
                elif current_mtime > indexed_mtime + 1:
                    # File changed since it was last indexed: drop stale chunks first
                    self.delete_by_source(file_path.name)
                    files_to_index.append(file_path)
                # else: already indexed and unchanged, skip
            
            skipped = len(all_files) - len(files_to_index)
            if skipped:
                logger.info(f"Skipping {skipped} already-indexed, unchanged file(s)")
            
            if not files_to_index:
                logger.info("No new or modified documents to index")
                return 0
            
            total_chunks = 0
            for file_path in files_to_index:
                try:
                    chunks = document_loader.load_document(file_path)
                    if chunks:
                        self.add_documents(chunks)
                        total_chunks += len(chunks)
                except Exception as e:
                    logger.warning(f"Skipping {file_path.name}: {e}")
            
            logger.info(f"Indexed {total_chunks} document chunks from {len(files_to_index)} file(s)")
            return total_chunks
            
        except Exception as e:
            logger.error(f"Error indexing documents: {e}")
            raise
    
    def clear_index(self):
        """Clear the entire vector store."""
        try:
            # Delete and recreate
            import shutil
            if self.persist_directory.exists():
                shutil.rmtree(self.persist_directory)
            
            self.persist_directory.mkdir(parents=True, exist_ok=True)
            self._load_or_create_vectorstore()
            
            logger.info("Vector store cleared")
            
        except Exception as e:
            logger.error(f"Error clearing index: {e}")
            raise
    
    def get_stats(self) -> dict:
        """
        Get statistics about the vector store.
        
        Returns:
            Dictionary with statistics
        """
        try:
            # ChromaDB collection stats
            collection = self.vectorstore._collection
            count = collection.count()
            
            return {
                "total_documents": count,
                "persist_directory": str(self.persist_directory)
            }
            
        except Exception as e:
            logger.error(f"Error getting stats: {e}")
            return {"error": str(e)}


# Global index instance
vector_index = VectorIndex()

