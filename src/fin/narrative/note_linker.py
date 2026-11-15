import re

class NoteLinker:
    def __init__(self):
        # note_number -> list of canonical field_ids
        self.note_to_fields: dict[str, list[str]] = {}

    def register_table_note_references(self, table_rows: list[dict], field_mappings: list[dict]):
        """
        Scans mapped rows and indexes their note references.
        """
        row_to_field = {}
        for m in field_mappings:
            for r_id in m.get("rows", []):
                row_to_field[r_id] = m.get("field")

        for r in table_rows:
            r_id = r.get("id")
            field_id = row_to_field.get(r_id)
            if not field_id:
                continue

            for note_num in r.get("note_refs", []):
                if note_num not in self.note_to_fields:
                    self.note_to_fields[note_num] = []
                if field_id not in self.note_to_fields[note_num]:
                    self.note_to_fields[note_num].append(field_id)

    def get_linked_fields_for_heading(self, heading_text: str) -> list[str]:
        """
        Checks if heading corresponds to a known note number (e.g. '12. Langlopende schulden')
        and returns the linked canonical fields.
        """
        match = re.search(r"^(?:toelichting\s+|note\s+)?(\d{1,3})[\.\s]", heading_text.strip().lower())
        if match:
            num = match.group(1)
            return self.note_to_fields.get(num, [])
        return []
