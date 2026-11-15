from pathlib import Path
from src.fin.preprocess.detect import DocumentDetector
from src.fin.preprocess.page_finder import StatementPageFinder

def main():
    print("Testing document detector and page finder on sample report...")
    detector = DocumentDetector()
    page_finder = StatementPageFinder()

    # Test file 2: Fastned 2025 Annual Report (32.91 MB)
    print("\n--------------------------------------------------")
    print("Testing Full Annual Report: Fastned 2025 Annual Report...")
    fastned_id = "1eAsK0WksJ6LH-rkascr-82IGZfaVrocT"
    fastned_path = Path("data/fin/raw/fastned_2025.pdf")

    downloaded_fastned = detector.download_from_drive(fastned_id, fastned_path)
    print(f"Downloaded to {downloaded_fastned}")

    analysis_fastned = detector.analyze_pdf(downloaded_fastned)
    print("\nPDF Analysis:")
    print(f"  File: {analysis_fastned['file_name']}")
    print(f"  SHA256: {analysis_fastned['sha256'][:16]}...")
    print(f"  Page Count: {analysis_fastned['page_count']}")
    print(f"  Has Text Layer: {analysis_fastned['has_text_layer']}")
    print(f"  Detected Language: {analysis_fastned['language']}")

    pages_fastned = page_finder.find_statement_pages(downloaded_fastned, language=analysis_fastned["language"])
    statement_pages_fastned = [p for p, data in pages_fastned.items() if data["is_statement_page"]]
    print(f"\nStatement pages identified: {len(statement_pages_fastned)} pages found: {statement_pages_fastned}")
    for p in statement_pages_fastned[:10]:
        print(f"  Page {p}: Type={pages_fastned[p]['page_type']}, Confidence={pages_fastned[p]['confidence']}")


if __name__ == "__main__":
    main()
