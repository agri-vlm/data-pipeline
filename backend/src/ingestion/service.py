"""Ingests one declared source into Bronze."""

from pathlib import Path

import duckdb

from src.ingestion.bronze_store import BronzeStore
from src.ingestion.source_definition import SourceDefinition
from src.ingestion.source_reader import SourceReader


class IngestionService:
    """Turns one declared source into a Bronze snapshot."""

    def __init__(self, bronze: BronzeStore) -> None:
        self._bronze = bronze

    def ingest(self, definition: SourceDefinition) -> Path:
        """Stores a source revision, or returns the stored one if its inputs are unchanged.

        Args:
            definition: The source to read.

        Returns:
            Path of the snapshot manifest.

        Raises:
            ValueError: The source cannot be read, the revision is stored with different inputs, the image source is
                not in Bronze, an image name occurs twice, or a record refers to a missing image.
        """
        reader = SourceReader(definition)
        snapshot = reader.snapshot()
        if manifest_path := self._bronze.find_snapshot(snapshot):
            return manifest_path

        # The lock keeps a source delete from sweeping images that this snapshot does not list yet.
        with self._bronze.lock(), duckdb.connect() as connection:
            records = reader.read_records(connection)
            if definition.qa_only:
                return self._bronze.write_snapshot(snapshot, records, {}, connection)
            rows = records.filter("trim(image_id) <> ''").select("image_id").distinct().fetchall()
            referenced_ids = {image_id for (image_id,) in rows}
            if definition.image_source:
                stored = self._bronze.load_images(definition.image_source, connection)
                images = {image_id: sha256 for image_id, sha256 in stored.items() if image_id in referenced_ids}
            else:
                images = self._store_images(definition.name, reader)
            if missing := sorted(referenced_ids - images.keys()):
                raise ValueError(f"{definition.name}: {len(missing)} images are missing, such as {missing[:3]}")
            return self._bronze.write_snapshot(snapshot, records, images, connection)

    def _store_images(self, source_name: str, reader: SourceReader) -> dict[str, str]:
        images: dict[str, str] = {}
        repeated: set[str] = set()
        for image in reader.iter_images():
            if image.image_id in images:
                repeated.add(image.image_id)
            images[image.image_id] = self._bronze.store_image(image.content)
        if repeated:
            raise ValueError(
                f"{source_name}: {len(repeated)} image names occur more than once, such as {sorted(repeated)[:3]}"
            )
        return images
