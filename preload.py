"""Imported by the fork server at startup: loads MarkItDown once for every worker to inherit."""
import worker

worker.make_undumpable()  # workers fork from here and inherit it
worker.load()
