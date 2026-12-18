import os
from pymongo import AsyncMongoClient
from content_service.infrastructure.database.corpus_repository import MongoCorpusRepository
from content_service.application.services.queries.corpus_query_service import CorpusQueryService
from content_service.application.services.commands.corpus_command_service import CorpusCommandService
from content_service.presentation.api.controllers.corpus_controller import CorpusController
from content_service.infrastructure.database.distributed_aggregation import MongoDistributedAggregation
from content_service.application.services.queries.distributed_aggregation_query_service import DistributedAggregationQueryService
from content_service.presentation.api.controllers.distributed_aggregation_controller import DistributedAggregationController
from content_service.infrastructure.database.cluster_status import MongoClusterStatus
from content_service.application.services.queries.cluster_status_query_service import ClusterStatusQueryService
from content_service.presentation.api.controllers.cluster_status_controller import ClusterStatusController
from content_service.application.services.queries.player_profile_query_service import PlayerProfileQueryService
from content_service.infrastructure.database.player_profiles import MongoPlayerProfiles
from content_service.infrastructure.database.cluster_status import MemberCounters
from content_service.infrastructure.database.read_preference import read_preference_from_env
from content_service.infrastructure.database.read_workload import MongoReadWorkloadControl, MongoShadowReader
from content_service.application.services.commands.read_workload_command_service import ReadWorkloadCommandService
from content_service.application.services.queries.read_workload_query_service import ReadWorkloadQueryService
from content_service.application.services.queries.tournament_query_service import TournamentQueryService
from content_service.infrastructure.database.tournament_statistics import MongoTournamentStatistics
from content_service.application.services.queries.routing_comparison_query_service import RoutingComparisonQueryService
from content_service.infrastructure.database.routing_comparison import MongoRoutingComparison

def search_index_events_enabled() -> bool:
    """`search.index` events are opt-in (SEARCH_INDEX_EVENTS=1): only stands with a search worker enable them."""
    return os.environ.get('SEARCH_INDEX_EVENTS', '').strip().lower() in ('1', 'true', 'yes')


async def build_runtime():
    client = AsyncMongoClient(os.environ['MONGO_URL'], serverSelectionTimeoutMS=5000, tz_aware=True)
    repository = MongoCorpusRepository(client.get_database('content'), index_events=search_index_events_enabled(),
                                       read_preference=read_preference_from_env())
    repository.bind_ledgers()
    await repository.initialize()
    return client, repository, CorpusController(CorpusQueryService(repository)), CorpusCommandService(repository)


def build_distributed_controller(client) -> DistributedAggregationController:
    """Read-only map-reduce slice; shares the API's Mongo client (mongos on the cs-sharded stack)."""
    reader = MongoDistributedAggregation(client.get_database('content'), read_preference_from_env())
    return DistributedAggregationController(DistributedAggregationQueryService(reader))


def build_cluster_status(client) -> MongoClusterStatus:
    """Includes per-member opcounters through direct member connections (closed with `close()`)."""
    return MongoClusterStatus(client, counters=MemberCounters(os.environ.get('MONGO_URL')))


def build_cluster_controller(status: MongoClusterStatus) -> ClusterStatusController:
    return ClusterStatusController(ClusterStatusQueryService(status))


def build_player_profiles(client) -> PlayerProfileQueryService:
    return PlayerProfileQueryService(MongoPlayerProfiles(client.get_database('content'), read_preference_from_env()))


def build_tournaments(client) -> TournamentQueryService:
    return TournamentQueryService(MongoTournamentStatistics(client.get_database('content'), read_preference_from_env()))


def build_routing_comparison(client) -> RoutingComparisonQueryService:
    return RoutingComparisonQueryService(MongoRoutingComparison(client.get_database('content'), read_preference_from_env()))


async def build_read_workload(client) -> tuple[ReadWorkloadCommandService, ReadWorkloadQueryService]:
    control = MongoReadWorkloadControl(client.get_database('content'))
    await control.initialize()
    return ReadWorkloadCommandService(control), ReadWorkloadQueryService(control)


def build_shadow_reader(client) -> MongoShadowReader:
    return MongoShadowReader(client.get_database('content'), read_preference_from_env())
