from huggingface_hub import snapshot_download


def main():
    snapshot_download(
        repo_id="docling-project/docling-models",
        local_dir="./docling-models",
        revision="main",           # or "v2.3.0" if you want that exact tag
        local_dir_use_symlinks=False,  # optional, but often nicer on Windows/air-gapped deployments
        resume_download=True           # auto-resume on transient failures
    )

if __name__ == "__main__":
    main()