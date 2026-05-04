#!/usr/bin/env python3
"""
PeachTree OS - Command History Tracker
Monitors bash history and learns patterns.
"""

import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path
from collections import Counter, defaultdict
from typing import List, Dict, Tuple


class CommandTracker:
    """Tracks command history and detects patterns."""
    
    def __init__(self, db_path: str = "~/.peachtree/commands.db"):
        self.db_path = Path(db_path).expanduser()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path))
        self._init_db()
    
    def _init_db(self):
        """Initialize database schema."""
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS commands (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                command TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                exit_code INTEGER,
                duration_ms INTEGER
            )
        """)
        
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS patterns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                pattern TEXT NOT NULL UNIQUE,
                frequency INTEGER DEFAULT 1,
                last_seen TEXT,
                suggested_tool_name TEXT
            )
        """)
        self.conn.commit()
    
    def log_command(self, command: str, exit_code: int = 0, duration_ms: int = 0):
        """Log a command to the database."""
        timestamp = datetime.now().isoformat()
        self.conn.execute(
            "INSERT INTO commands (command, timestamp, exit_code, duration_ms) VALUES (?, ?, ?, ?)",
            (command, timestamp, exit_code, duration_ms)
        )
        self.conn.commit()
        
        # Update pattern frequency
        self._update_pattern(command)
    
    def _update_pattern(self, command: str):
        """Update pattern frequency."""
        # Normalize command (remove arguments that change)
        normalized = self._normalize_command(command)
        
        cursor = self.conn.execute(
            "SELECT frequency FROM patterns WHERE pattern = ?",
            (normalized,)
        )
        row = cursor.fetchone()
        
        if row:
            # Increment frequency
            self.conn.execute(
                "UPDATE patterns SET frequency = frequency + 1, last_seen = ? WHERE pattern = ?",
                (datetime.now().isoformat(), normalized)
            )
        else:
            # Insert new pattern
            self.conn.execute(
                "INSERT INTO patterns (pattern, last_seen) VALUES (?, ?)",
                (normalized, datetime.now().isoformat())
            )
        self.conn.commit()
    
    def _normalize_command(self, command: str) -> str:
        """Normalize command by removing variable parts."""
        # Simple normalization: keep command structure
        parts = command.split()
        if not parts:
            return command
        
        # Keep first command and any pipes/operators
        normalized_parts = [parts[0]]
        for part in parts[1:]:
            if part in ['|', '&&', '||', '>', '>>', '<', ';']:
                normalized_parts.append(part)
            elif part.startswith('-'):
                normalized_parts.append(part)  # Keep flags
        
        return ' '.join(normalized_parts)
    
    def get_frequent_patterns(self, min_frequency: int = 3) -> List[Tuple[str, int]]:
        """Get command patterns that occur frequently."""
        cursor = self.conn.execute(
            "SELECT pattern, frequency FROM patterns WHERE frequency >= ? ORDER BY frequency DESC",
            (min_frequency,)
        )
        return cursor.fetchall()
    
    def get_recent_commands(self, limit: int = 10) -> List[str]:
        """Get recent commands."""
        cursor = self.conn.execute(
            "SELECT command FROM commands ORDER BY timestamp DESC LIMIT ?",
            (limit,)
        )
        return [row[0] for row in cursor.fetchall()]
    
    def predict_next_command(self, partial: str = "") -> List[str]:
        """Predict next command based on history."""
        if not partial:
            # Return most frequent commands
            cursor = self.conn.execute(
                "SELECT command FROM commands GROUP BY command ORDER BY COUNT(*) DESC LIMIT 5"
            )
            return [row[0] for row in cursor.fetchall()]
        
        # Return commands that start with partial
        cursor = self.conn.execute(
            "SELECT command FROM commands WHERE command LIKE ? GROUP BY command ORDER BY COUNT(*) DESC LIMIT 5",
            (f"{partial}%",)
        )
        return [row[0] for row in cursor.fetchall()]
    
    def get_command_stats(self) -> Dict:
        """Get overall command statistics."""
        cursor = self.conn.execute("SELECT COUNT(*) FROM commands")
        total = cursor.fetchone()[0]
        
        cursor = self.conn.execute("SELECT COUNT(DISTINCT command) FROM commands")
        unique = cursor.fetchone()[0]
        
        cursor = self.conn.execute("SELECT COUNT(*) FROM patterns WHERE frequency >= 3")
        patterns = cursor.fetchone()[0]
        
        return {
            "total_commands": total,
            "unique_commands": unique,
            "frequent_patterns": patterns
        }


def import_bash_history(tracker: CommandTracker, limit: int = 100):
    """Import commands from bash history."""
    history_file = Path.home() / ".bash_history"
    
    if not history_file.exists():
        print(f"⚠️  Bash history not found at {history_file}")
        return 0
    
    with open(history_file, 'r', errors='ignore') as f:
        lines = f.readlines()
    
    # Take last N commands
    recent_commands = lines[-limit:] if len(lines) > limit else lines
    
    imported = 0
    for cmd in recent_commands:
        cmd = cmd.strip()
        if cmd and not cmd.startswith('#'):
            tracker.log_command(cmd)
            imported += 1
    
    return imported


if __name__ == "__main__":
    # Demo usage
    tracker = CommandTracker()
    
    # Import bash history
    print("🌳 PeachTree OS - Command Tracker")
    print("=" * 50)
    
    imported = import_bash_history(tracker, limit=100)
    print(f"✅ Imported {imported} commands from bash history")
    
    # Show stats
    stats = tracker.get_command_stats()
    print(f"\n📊 Statistics:")
    print(f"   Total commands: {stats['total_commands']}")
    print(f"   Unique commands: {stats['unique_commands']}")
    print(f"   Frequent patterns: {stats['frequent_patterns']}")
    
    # Show frequent patterns
    print(f"\n🔥 Most Frequent Patterns:")
    patterns = tracker.get_frequent_patterns(min_frequency=3)
    for pattern, freq in patterns[:10]:
        print(f"   [{freq:3d}x] {pattern}")
    
    # Show predictions
    print(f"\n🔮 Command Predictions:")
    predictions = tracker.predict_next_command()
    for i, pred in enumerate(predictions, 1):
        print(f"   {i}. {pred}")
