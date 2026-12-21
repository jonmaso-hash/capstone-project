"""The extraction records behind one fixture order, read from its fixture database (read-only, optional).

Only the order's analysis document is read: its statement texts and how many deck sentences extraction left
uncovered. Nothing else in the database (checkout fields included) is read or printed.
"""
import sqlite3


class Records:
    def __init__(self, statements, uncovered):
        self.statements = statements
        self.uncovered = uncovered

    def states(self, pattern):
        return any(pattern.search(s) for s in self.statements)


def load(db_path, order_prefix):
    db = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)
    try:
        row = db.execute('SELECT analysis_document_id FROM billing_zeldaorder WHERE replace(id, "-", "") LIKE ?',
                         (order_prefix.replace('-', '') + '%',)).fetchone()
        if not row or row[0] is None:
            return None
        doc = row[0]
        statements = [r[0] or '' for r in db.execute(
            'SELECT insight_text FROM zelda_api_intelligenceinsight WHERE document_id = ?', (doc,))]
        try:  # the column arrived with migration 0047; older fixture databases do not have it
            uncovered = db.execute('SELECT extraction_uncovered_sentences FROM zelda_api_documentsource WHERE id = ?',
                                   (doc,)).fetchone()
        except sqlite3.OperationalError:
            uncovered = None
        return Records(statements, uncovered[0] if uncovered else None)
    finally:
        db.close()
