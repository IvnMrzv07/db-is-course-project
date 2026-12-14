# Module and Class Diagrams

## Running modules

The `cs-sharded` Compose project runs MongoDB 7 as three single-member shard replica sets, one single-member config server replica set and a `mongos` router. Both Ingestion and Content use the router and own separate MongoDB databases. `content.source_documents` uses `{_id: "hashed"}`. The other Content collections and the Ingestion collections remain on their respective database primary shards. The default `cs-coursework` project uses one MongoDB member and combines the two Content worker roles in one process. The `cs-replicated` overlay runs that same application with three voting MongoDB members. Full-text search requires `cs-sharded`.

Nginx routes `/api/v1/replays` and `/api/v1/snapshots` to Ingestion, and `/api/v1/search` and `/api/v1/search/status` to Search. Content handles `/api/v1/documents`, `/api/v1/corpus/statistics`, `/api/v1/cluster/status` and `/api/v1/distributed/map-reduce`. The Statistics and Distributed Queries pages use the distributed route. Statistics offers players by series or map, teams by series, and map counts. MongoDB combines shard results before Content returns them. [Runtime details](stages9-12-runtime.md)

[Editable Mermaid source](diagrams/modules.mmd) · [PNG](diagrams/images/modules.png)

![Running modules on cs-sharded](diagrams/images/modules.png)

## Cluster topologies

The replicated stands run every MongoDB group as a three-member replica set. `cs-replicated` (port 8083) has the voting members of `rs0`. `cs-sharded-replicated` (port 8084) has the config server set `cfg-rs` and the shards `shard1-rs`, `shard2-rs` and `shard3-rs`, each with three data-bearing members behind one `mongos`. The «Журнал» page shows member roles from `/api/v1/cluster/status`. [Verification](coursework/stages/sharded-replicated-summary/results.md)

[Editable Mermaid source](diagrams/cluster-topologies.mmd) · [PNG](diagrams/images/cluster-topologies.png)

![MongoDB replica set and sharded replicated cluster topologies](diagrams/images/cluster-topologies.png)

## Runtime classes

The classes in this view participate in the running Ingestion, Content and Search slices. Interface realization arrows represent Python protocol implementation. The worker and dispatcher paths are shown in the document flow below. [Code inventory](code-inventory.md)

[Editable Mermaid source](diagrams/stage5-class-architecture.mmd) · [PNG](diagrams/images/stage5-class-architecture.png)

![Runtime classes for Content, Ingestion and Search](diagrams/images/stage5-class-architecture.png)

## Service design classes

The following six diagrams record the original layered and hexagonal service designs. Competition, Identity and Analytics are skeleton packages. The running Ingestion, Content and Search slices use the classes in the runtime view above.

## Competition Classes

[Editable Mermaid source](diagrams/competition-classes.mmd)

```mermaid
---
title: "Competition service: target domain model (extension design, not the running runtime; see stage5-class-architecture)"
---
%% Target domain model for the planned extension. The running slices are drawn in stage5-class-architecture.mmd.
classDiagram
    class MatchController {
        MatchCommandService commands
        MatchQueryService queries
    }
    class MatchCommandService {
        MatchRepository repository
        UnitOfWork unit_of_work
    }
    class MatchQueryService {
        MatchRepository repository
    }
    class CreateMatch {
        UUID tournament_id
        UUID team1_id
        UUID team2_id
        datetime started_at
        int best_of
    }
    class UpdateMatch {
        UUID id
        int expected_version
        UUID tournament_id
        UUID team1_id
        UUID team2_id
    }
    class MatchDTO {
        UUID id
        int version
        UUID tournament_id
        UUID team1_id
        UUID team2_id
    }
    class MatchRepository {
        <<interface>>
        create(entity)
        get(entity_id)
        list(limit, offset)
        update(entity, expected_version)
        delete(entity_id, expected_version)
    }
    class MatchRepositoryAdapter {
        str connection_url
    }
    class UnitOfWork {
        <<interface>>
        add_message(message)
        commit()
        rollback()
    }
    class DatabaseUnitOfWork {
        str connection_url
    }
    class Match {
        UUID id
        int version
        UUID tournament_id
        UUID team1_id
        UUID team2_id
    }
    class MapResult {
        UUID id
        int version
        UUID match_id
        str map_name
        int map_number
    }
    class PlayerMapStats {
        UUID id
        int version
        UUID player_id
        UUID team_id
        int kills
    }
    class MatchLineup {
        UUID id
        int version
        UUID match_id
        UUID team_id
        tuple player_ids
    }
    class ImportMatchConsumer {
        ImportMatchService service
    }
    class ImportMatchService {
        MatchRepository repository
        UnitOfWork unit_of_work
    }
    MatchController --> MatchCommandService
    MatchController --> MatchQueryService
    MatchCommandService --> CreateMatch
    MatchCommandService --> UpdateMatch
    MatchCommandService --> MatchRepository
    MatchCommandService --> UnitOfWork
    MatchQueryService --> MatchRepository
    MatchQueryService --> MatchDTO
    MatchRepositoryAdapter ..|> MatchRepository
    DatabaseUnitOfWork ..|> UnitOfWork
    MatchRepository --> Match
    Match *-- MapResult
    MapResult *-- PlayerMapStats
    Match *-- MatchLineup
    ImportMatchConsumer --> ImportMatchService
    ImportMatchService --> MatchRepository
    ImportMatchService --> UnitOfWork
    class Player {
        UUID id
        int version
        str nickname
        str real_name
        str country_code
    }
    MatchLineup --> Player : player_ids
    class Team {
        UUID id
        int version
        str name
        str region
        datetime founded_at
    }
    Match --> Team : team IDs
    class Tournament {
        UUID id
        int version
        str name
        str discipline
        datetime starts_at
    }
    Match --> Tournament : tournament_id
```

## Content Classes

[Editable Mermaid source](diagrams/content-classes.mmd)

```mermaid
---
title: "Content service: target domain model (extension design, not the running runtime; see stage5-class-architecture)"
---
%% Target domain model for the planned extension. The running slices are drawn in stage5-class-architecture.mmd.
classDiagram
    class ArticleController {
        ArticleCommandService commands
        ArticleQueryService queries
    }
    class ArticleCommandService {
        ArticleRepository repository
        UnitOfWork unit_of_work
    }
    class ArticleQueryService {
        ArticleRepository repository
    }
    class ArticleRepository {
        <<interface>>
    }
    class MongoArticleRepository {
        str connection_url
    }
    class SourceDocumentBatchConsumer {
        SourceDocumentCommandService service
    }
    class SourceDocumentCommandService {
        SourceDocumentRepository repository
        UnitOfWork unit_of_work
    }
    class SourceDocumentRepository {
        <<interface>>
    }
    class MongoSourceDocumentRepository {
        str connection_url
    }
    class SourceDocument {
        UUID id
        int version
        str title
        str text
        str language
    }
    class UnitOfWork {
        <<interface>>
        add_event(event)
        commit()
    }
    class MongoUnitOfWork {
        str connection_url
    }
    class CorpusStatisticsQueryServiceController {
        CorpusStatisticsQueryService service
    }
    class CorpusStatisticsQueryService {
        CorpusStatisticsReader reader
    }
    class CorpusStatisticsReader {
        <<interface>>
        sample(corpus_scope)
    }
    class MongoCorpusStatisticsReader {
        str connection_url
    }
    ArticleController --> ArticleCommandService
    ArticleController --> ArticleQueryService
    ArticleCommandService --> ArticleRepository
    ArticleCommandService --> UnitOfWork
    ArticleQueryService --> ArticleRepository
    MongoArticleRepository ..|> ArticleRepository
    SourceDocumentBatchConsumer --> SourceDocumentCommandService
    SourceDocumentCommandService --> SourceDocumentRepository
    SourceDocumentCommandService --> UnitOfWork
    MongoSourceDocumentRepository ..|> SourceDocumentRepository
    SourceDocumentRepository --> SourceDocument
    MongoUnitOfWork ..|> UnitOfWork
    CorpusStatisticsQueryServiceController --> CorpusStatisticsQueryService
    CorpusStatisticsQueryService --> CorpusStatisticsReader
    MongoCorpusStatisticsReader ..|> CorpusStatisticsReader
    class Article {
        UUID id
        int version
        str title
        str body
        UUID match_id
    }
    ArticleRepository --> Article : stores
    class ArticleDTO {
        UUID id
        int version
        str title
        str body
        UUID match_id
    }
    ArticleQueryService --> ArticleDTO : returns
    class CorpusStatisticsDTO {
        str corpus_scope
        int stored_documents
        float durable_documents_per_second
        datetime sampled_at
        int indexed_documents
    }
    CorpusStatisticsQueryService --> CorpusStatisticsDTO : returns
```

## Analytics Classes

[Editable Mermaid source](diagrams/analytics-classes.mmd)

```mermaid
---
title: "Analytics service: target domain model (extension design, not the running runtime; see stage5-class-architecture)"
---
%% Target domain model for the planned extension. The running slices are drawn in stage5-class-architecture.mmd.
classDiagram
    class ComparisonServiceController {
        ComparisonService service
    }
    class ComparisonService {
        StatisticsReader reader
        ComparisonCache cache
    }
    class StatisticsReader {
        <<interface>>
        compare(query)
        recommend_matches(team_id, limit)
    }
    class StatisticsReaderAdapter {
        str connection_url
    }
    class ComparisonCache {
        <<interface>>
        get(key)
        put(key, value, ttl_seconds)
    }
    class RedisComparisonCache {
        str connection_url
    }
    class RelationshipService {
        RelationshipReader reader
    }
    class RelationshipReader {
        <<interface>>
        find_connections(player_id, max_depth)
    }
    class RelationshipReaderAdapter {
        str connection_url
    }
    class RecommendationService {
        StatisticsReader reader
    }
    class StatisticsEventConsumer {
        StatisticsProjectionService service
    }
    class StatisticsProjectionService {
        StatisticsProjection projection
    }
    class StatisticsProjection {
        <<interface>>
        apply(event)
        rebuild()
    }
    class StatisticsProjectionAdapter {
        str connection_url
    }
    ComparisonServiceController --> ComparisonService
    ComparisonService --> StatisticsReader
    ComparisonService --> ComparisonCache
    StatisticsReaderAdapter ..|> StatisticsReader
    RedisComparisonCache ..|> ComparisonCache
    RelationshipService --> RelationshipReader
    RelationshipReaderAdapter ..|> RelationshipReader
    RecommendationService --> StatisticsReader
    StatisticsEventConsumer --> StatisticsProjectionService
    StatisticsProjectionService --> StatisticsProjection
    StatisticsProjectionAdapter ..|> StatisticsProjection
    class ComparisonQuery {
        UUID team1_id
        UUID team2_id
        datetime starts_at
        datetime ends_at
        str map_name
    }
    ComparisonService --> ComparisonQuery : input
    class TeamComparisonDTO {
        UUID team1_id
        UUID team2_id
        int head_to_head_matches
        int team1_wins
        int team2_wins
    }
    ComparisonService --> TeamComparisonDTO : returns
    class RelationshipDTO {
        tuple player_ids
        tuple team_ids
        tuple evidence_match_ids
        str relationship_kind
        datetime observed_from
    }
    RelationshipService --> RelationshipDTO : returns
```

## Search Classes

[Editable Mermaid source](diagrams/search-classes.mmd)

```mermaid
---
title: "Search service: target domain model (extension design, not the running runtime; see stage5-class-architecture)"
---
%% Target domain model for the planned extension. The running slices are drawn in stage5-class-architecture.mmd.
classDiagram
    class SearchServiceController {
        SearchService service
    }
    class SearchService {
        SearchReader reader
        SearchCache cache
        SearchHistory history
    }
    class SearchQueryDTO {
        str text
        str corpus_scope
        str language
        str mode
        tuple filters
    }
    class SearchResultDTO {
        tuple hits
        int total
        str index_generation
        datetime updated_at
    }
    class SearchReader {
        <<interface>>
        search(query)
    }
    class ElasticsearchReader {
        str connection_url
    }
    class SearchCache {
        <<interface>>
        get(key)
        put(key, result, ttl_seconds)
    }
    class RedisSearchCache {
        str connection_url
    }
    class SearchHistory {
        <<interface>>
        record(entry)
        recent(limit)
    }
    class ElasticsearchHistory {
        str connection_url
    }
    class IndexingEventConsumer {
        IndexingService service
    }
    class IndexingService {
        SearchIndex index
    }
    class SearchIndex {
        <<interface>>
        apply(event)
        rebuild(corpus_scope)
    }
    class ElasticsearchIndex {
        str connection_url
    }
    SearchServiceController --> SearchService
    SearchService --> SearchQueryDTO
    SearchService --> SearchResultDTO
    SearchService --> SearchReader
    SearchService --> SearchCache
    SearchService --> SearchHistory
    ElasticsearchReader ..|> SearchReader
    RedisSearchCache ..|> SearchCache
    ElasticsearchHistory ..|> SearchHistory
    IndexingEventConsumer --> IndexingService
    IndexingService --> SearchIndex
    ElasticsearchIndex ..|> SearchIndex
    class SearchHitDTO {
        UUID entity_id
        str entity_type
        str title
        str snippet
        tuple highlights
    }
    SearchResultDTO --> SearchHitDTO : hits
    class SearchHistoryDTO {
        str query
        str corpus_scope
        str status
        int result_count
        float duration_ms
    }
    SearchHistory --> SearchHistoryDTO : records
```

## Identity Classes

[Editable Mermaid source](diagrams/identity-classes.mmd)

```mermaid
---
title: "Identity service: target domain model (extension design, not the running runtime; see stage5-class-architecture)"
---
%% Target domain model for the planned extension. The running slices are drawn in stage5-class-architecture.mmd.
classDiagram
    class AccountCommandServiceController {
        AccountCommandService service
    }
    class AccountCommandService {
        UserRepository users
        PasswordHasher hasher
        CredentialIssuer credentials
        UnitOfWork unit_of_work
    }
    class AccountQueryService {
        UserRepository users
    }
    class AccountDTO {
        UUID id
        str email
        str display_name
        tuple roles
        int version
    }
    class UserRepository {
        <<interface>>
    }
    class UserRepositoryAdapter {
        str connection_url
    }
    class PasswordHasher {
        <<interface>>
        hash(password)
        verify(password, password_hash)
    }
    class PasswordHashingAdapter {
        str connection_url
    }
    class CredentialIssuer {
        <<interface>>
        issue(user_id)
        revoke(credential)
    }
    class CredentialIssuerAdapter {
        str connection_url
    }
    class BookmarkCommandService {
        BookmarkRepository bookmarks
        UnitOfWork unit_of_work
    }
    class BookmarkQueryService {
        BookmarkRepository bookmarks
    }
    class BookmarkRepository {
        <<interface>>
    }
    class BookmarkRepositoryAdapter {
        str connection_url
    }
    AccountCommandServiceController --> AccountCommandService
    AccountCommandService --> UserRepository
    AccountCommandService --> PasswordHasher
    AccountCommandService --> CredentialIssuer
    AccountCommandService --> AccountDTO
    AccountQueryService --> UserRepository
    AccountQueryService --> AccountDTO
    UserRepositoryAdapter ..|> UserRepository
    PasswordHashingAdapter ..|> PasswordHasher
    CredentialIssuerAdapter ..|> CredentialIssuer
    BookmarkCommandService --> BookmarkRepository
    BookmarkQueryService --> BookmarkRepository
    BookmarkRepositoryAdapter ..|> BookmarkRepository
    class User {
        UUID id
        int version
        str email
        str display_name
        str password_hash
    }
    UserRepository --> User : stores
    class Bookmark {
        UUID id
        int version
        UUID user_id
        str target_type
        UUID target_id
    }
    BookmarkRepository --> Bookmark : stores
    class RegistrationDTO {
        str email
        str display_name
        str password
    }
    AccountCommandService --> RegistrationDTO : input
```

## Ingestion Classes

[Editable Mermaid source](diagrams/ingestion-classes.mmd)

```mermaid
---
title: "Ingestion service: target domain model (extension design, not the running runtime; see stage5-class-architecture)"
---
%% Target domain model for the planned extension. The running slices are drawn in stage5-class-architecture.mmd.
classDiagram
    class ReplayCommandServiceController {
        ReplayCommandService service
    }
    class ReplayCommandService {
        ReplayJobRepository jobs
        RateController pacer
        DatasetReader reader
        CommandPublisher publisher
        UnitOfWork unit_of_work
    }
    class ReplayJobRepository {
        <<interface>>
    }
    class ReplayJobRepositoryAdapter {
        str connection_url
    }
    class RateController {
        <<interface>>
        set_rate(job_id, documents_per_second)
        acquire(job_id, documents)
    }
    class AsyncioRateController {
        str connection_url
    }
    class DatasetReader {
        <<interface>>
        read_matches(snapshot_path, checkpoint, limit)
        read_documents(snapshot_path, checkpoint, limit)
    }
    class KaggleAndTextFileReader {
        str connection_url
    }
    class CommandPublisher {
        <<interface>>
        publish_match_batch(command)
        publish_document_batch(command)
    }
    class RabbitMQCommandPublisher {
        str connection_url
    }
    class ImportService {
        ImportJobRepository jobs
        DatasetReader reader
        CommandPublisher publisher
        UnitOfWork unit_of_work
    }
    class EnrichmentService {
        MetadataProvider provider
        EnrichmentJobRepository jobs
        IdentityCandidateRepository candidates
        UnitOfWork unit_of_work
    }
    class MetadataProvider {
        <<interface>>
        fetch(entity_type, external_ids)
    }
    class PandaScoreAdapter {
        str base_url
        str api_key
    }
    class LiquipediaAdapter {
        str base_url
        str api_key
    }
    class BatchCompletedConsumer {
        BatchCompletionService service
    }
    class BatchCompletionService {
        ImportJobRepository imports
        ReplayJobRepository replays
        UnitOfWork unit_of_work
    }
    ReplayCommandServiceController --> ReplayCommandService
    ReplayCommandService --> ReplayJobRepository
    ReplayCommandService --> RateController
    ReplayCommandService --> DatasetReader
    ReplayCommandService --> CommandPublisher
    ReplayJobRepositoryAdapter ..|> ReplayJobRepository
    AsyncioRateController ..|> RateController
    KaggleAndTextFileReader ..|> DatasetReader
    RabbitMQCommandPublisher ..|> CommandPublisher
    ImportService --> DatasetReader
    ImportService --> CommandPublisher
    EnrichmentService --> MetadataProvider
    PandaScoreAdapter ..|> MetadataProvider
    LiquipediaAdapter ..|> MetadataProvider
    BatchCompletedConsumer --> BatchCompletionService
    BatchCompletionService --> ReplayJobRepository
    class ReplayJob {
        UUID id
        int version
        str source_snapshot
        str corpus_scope
        str status
    }
    ReplayJobRepository --> ReplayJob : stores
    class StartReplayDTO {
        str snapshot_path
        str corpus_scope
        int target_documents_per_second
        UUID actor_id
        str idempotency_key
    }
    ReplayCommandService --> StartReplayDTO : input
    class JobProgressDTO {
        UUID job_id
        str status
        int attempted
        int accepted
        int rejected
    }
    ImportService --> JobProgressDTO : returns
```

## Document Flow

The sequence follows an import batch through both durable outboxes, then shows how aggregation and full-text search read the data. The MongoDB lifelines refer to separate logical databases reached through the same `mongos`. The `load-cs` workload skips search indexing. A broker ACK follows the successful database operation in each consumer shown here.

[Editable Mermaid source](diagrams/document-flow.mmd) · [PNG](diagrams/images/document-flow.png)

![Replay, aggregation and search flow on cs-sharded](diagrams/images/document-flow.png)
