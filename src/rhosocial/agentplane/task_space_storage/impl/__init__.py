# src/rhosocial/agentplane/task_space_storage/impl/__init__.py

"""One subpackage per database the task-space storage supports.

A database implementation owns everything that is specific to it: the record
definitions, the column vocabulary and named queries, the migration list, the
storage module and the manager twins. The package above only re-exports the
implementation this distribution ships; a second database is another sibling
here, never an edit of this one.

PostgreSQL is the one implemented today (:mod:`~.postgres`), matching the
framework's deployment target.
"""
