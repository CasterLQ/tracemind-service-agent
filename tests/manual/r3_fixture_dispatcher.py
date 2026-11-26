"""Run the actual dispatcher using the protected isolated fixture settings."""

import argparse
import asyncio

from r3_fixture_server import fixture_settings

from retrieval_graph.processing_dispatcher import run

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    asyncio.run(run(fixture_settings(parser.parse_args().config)))
