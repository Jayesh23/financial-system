"""Minimal setup.py for editable install (older pip). Config is in pyproject.toml."""
from setuptools import setup

if __name__ == "__main__":
    setup(package_dir={"": "src"}, packages=["finance_tracer"])
