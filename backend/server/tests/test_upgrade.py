"""A Hop 1.x database opens under 2.0's names with nothing lost."""
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from hop.server import HopServer
from hop.upgrade import RENAMED_TABLES


class UpgradeFromV1Tests(unittest.TestCase):
    def test_v1_tables_are_renamed_and_reopening_changes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'hop.sqlite3'

            def open_server() -> None:
                with HopServer(('127.0.0.1', 0), db, 'k' * 40, 'http://127.0.0.1'):
                    pass

            open_server()
            with closing(sqlite3.connect(db)) as c, c:
                for old, (new, columns) in RENAMED_TABLES.items():
                    if old != new:
                        c.execute(f'ALTER TABLE {new} RENAME TO {old}')
                    for before, after in columns.items():
                        c.execute(f'ALTER TABLE {old} RENAME COLUMN {after} TO {before}')
                nid = c.execute("INSERT INTO nodes(name,provider,location,specs,price) VALUES ('hk','','','','')").lastrowid
                c.execute('INSERT INTO flux_node_links(pulse_node_id,flux_node_id,linked_at) VALUES (?,7,1)', (nid,))
                c.execute("INSERT INTO flux_pending_tickets(ticket_key,flux_token,pulse_node_id,created_at) VALUES ('k','t',?,4102444800)", (nid,))
                c.execute("INSERT INTO singbox_user_profiles(flux_user_id,public_host,updated_at) VALUES (6,'hop.example.com',1)")
                c.execute("INSERT INTO mcp_tokens(name,token_prefix,token_hash,created_at,updated_at,last_tool) "
                          "VALUES ('a','p','h',1,1,'pulse_flux_routes_query')")

            for _ in range(2):
                open_server()
                with closing(sqlite3.connect(db)) as c:
                    left = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE sql LIKE '%flux%' OR sql LIKE '%pulse_node%'")]
                    self.assertEqual(left, [])
                    self.assertEqual(c.execute('SELECT monitor_node_id,forwarder_node_id FROM forwarder_node_links').fetchall(), [(nid, 7)])
                    self.assertEqual(c.execute('SELECT forwarder_token,monitor_node_id FROM forwarder_pending_tickets').fetchall(), [('t', nid)])
                    self.assertEqual(c.execute('SELECT forwarder_user_id,public_host FROM singbox_user_profiles').fetchall(), [(6, 'hop.example.com')])
                    self.assertEqual(c.execute('SELECT last_tool FROM mcp_tokens').fetchone()[0], 'hop_forwarder_routes_query')
                    self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(), [])


if __name__ == '__main__':
    unittest.main()
