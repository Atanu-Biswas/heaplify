"""Create the database tables: python -m stock_research.database.create_tables"""

from stock_research.data_collection.source_registry import SOURCE_HANDLERS
from stock_research.database import default_store


def main() -> None:
    store = default_store()
    store.create_tables()
    for code in SOURCE_HANDLERS:
        store.register_source(code)
    print("Tables are ready. Registered sources: " + ", ".join(SOURCE_HANDLERS))


if __name__ == "__main__":
    main()
