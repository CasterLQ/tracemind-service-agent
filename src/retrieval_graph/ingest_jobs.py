"""Compatibility entry point for the split job services."""

from retrieval_graph.apps.offline import index_application
from retrieval_graph.offline.executor import JobExecutor
from retrieval_graph.offline.jobs import JobDispatcher, JobSubmission
from retrieval_graph.storage.jobs import JobStore


class IngestJobs(JobSubmission, JobDispatcher):
    """Keep old callers and worker protocol while delegating offline execution."""

    def __init__(self, runtime):
        self.runtime = runtime
        JobDispatcher.__init__(self, runtime.settings, JobStore(runtime.metadata))

    async def execute(self, job):
        def factory(settings):
            return index_application(
                settings,
                vectors=self.runtime.vectors,
                embedding=self.runtime.embedding_client,
                fork_adapters=True,
            )

        await JobExecutor(self.settings, self.store, factory).execute(job)
