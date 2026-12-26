"""Launch the Windows trial with its own local database."""
from main import main


if __name__ == "__main__":
    raise SystemExit(main(trial=True))
