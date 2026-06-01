import time, logging, sys, os
from pathlib import Path
from dotenv import load_dotenv
from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler

load_dotenv("/opt/rnd_pipeline/.env")

INBOX_DIR = Path(os.getenv("INBOX_DIR", "/opt/rnd_pipeline/data/inbox"))
INBOX_DIR.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-8s %(name)s %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler("/opt/rnd_pipeline/logs/watcher.log"),
    ]
)
log = logging.getLogger("rnd.watcher")

SUPPORTED_EXTENSIONS = {".xlsx", ".xls", ".numbers"}

class BatchFileHandler(FileSystemEventHandler):
    def __init__(self):
        self._processing = set()

    def on_created(self, event):
        if event.is_directory:
            return
        
        path = Path(event.src_path)
        
        if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
            return
            
        if str(path) in self._processing:
            return
            
        self._processing.add(str(path))
        log.info(f"New file detected: {path.name}")
        
        time.sleep(5)
        
        self._run_pipeline(path)
        self._processing.discard(str(path))

    def on_moved(self, event):
        self.on_created(type("E", (), {"is_directory": False, "src_path": event.dest_path})())

    def _run_pipeline(self, path: Path):
        log.info(f"{'='*50}")
        log.info(f"Starting pipeline for: {path.name}")
        log.info(f"{'='*50}")
        
        try:
            sys.path.insert(0, "/opt/rnd_pipeline")
            from pipeline_local import run_pipeline

            if path.suffix.lower() == ".numbers":
                path = self._convert_numbers(path)
                if path is None:
                    log.error("Failed to convert numbers file")
                    return

            result = run_pipeline(excel_path=str(path))
            log.info(f"Pipeline result: {result}")
            
        except Exception as e:
            log.exception(f"Pipeline failed for {path.name}: {e}")

    def _convert_numbers(self, path: Path) -> Path:
        import subprocess
        inbox = path.parent
        
        result = subprocess.run(
            ["soffice", "--headless", "--convert-to", "xlsx", "--outdir", str(inbox), str(path)],
            capture_output=True, text=True, timeout=120
        )
        
        if result.returncode == 0:
            converted = inbox / (path.stem + ".xlsx")
            if converted.exists():
                log.info(f"Converted {path.name} -> {converted.name}")
                path.unlink()
                return converted
                
        log.error(f"LibreOffice conversion failed: {result.stderr}")
        return None

def main():
    log.info("RND Pipeline Watcher starting...")
    log.info(f"Watching: {INBOX_DIR}")

    existing = list(INBOX_DIR.glob("*.xlsx")) + list(INBOX_DIR.glob("*.xls")) + list(INBOX_DIR.glob("*.numbers"))
    
    if existing:
        log.info(f"Found {len(existing)} existing file(s) in inbox")
        handler = BatchFileHandler()
        for f in existing:
            handler._run_pipeline(f)

    handler = BatchFileHandler()
    observer = Observer()
    observer.schedule(handler, str(INBOX_DIR), recursive=False)
    observer.start()
    
    log.info("Watcher active. Waiting for new files...")

    try:
        while True:
            time.sleep(10)
            if int(time.time()) % 300 < 10:
                log.info("Watcher heartbeat - running normally.")
    except KeyboardInterrupt:
        observer.stop()
        log.info("Watcher stopped.")
        
    observer.join()

if __name__ == "__main__":
    main()
