# Code Inventory

Generated from the current Python source. These are typed architecture stubs, not completed runtime implementations.

## Competition service

| Module | Declared classes |
| --- | --- |
| [application/dtos/match_commands.py](../backend/competition_service/application/dtos/match_commands.py) | `CreateMatch`, `UpdateMatch` |
| [application/dtos/match_components_dto.py](../backend/competition_service/application/dtos/match_components_dto.py) | `PlayerMapStatsDTO`, `MapResultDTO`, `MatchLineupDTO` |
| [application/dtos/match_dto.py](../backend/competition_service/application/dtos/match_dto.py) | `MatchDTO` |
| [application/dtos/player_commands.py](../backend/competition_service/application/dtos/player_commands.py) | `CreatePlayer`, `UpdatePlayer` |
| [application/dtos/player_dto.py](../backend/competition_service/application/dtos/player_dto.py) | `PlayerDTO` |
| [application/dtos/team_commands.py](../backend/competition_service/application/dtos/team_commands.py) | `CreateTeam`, `UpdateTeam` |
| [application/dtos/team_dto.py](../backend/competition_service/application/dtos/team_dto.py) | `TeamDTO` |
| [application/dtos/tournament_commands.py](../backend/competition_service/application/dtos/tournament_commands.py) | `CreateTournament`, `UpdateTournament` |
| [application/dtos/tournament_dto.py](../backend/competition_service/application/dtos/tournament_dto.py) | `TournamentDTO` |
| [application/mappers/match_dto_mapper.py](../backend/competition_service/application/mappers/match_dto_mapper.py) | `MatchDTOMapper` |
| [application/mappers/player_dto_mapper.py](../backend/competition_service/application/mappers/player_dto_mapper.py) | `PlayerDTOMapper` |
| [application/mappers/team_dto_mapper.py](../backend/competition_service/application/mappers/team_dto_mapper.py) | `TeamDTOMapper` |
| [application/mappers/tournament_dto_mapper.py](../backend/competition_service/application/mappers/tournament_dto_mapper.py) | `TournamentDTOMapper` |
| [application/ports/unit_of_work.py](../backend/competition_service/application/ports/unit_of_work.py) | `UnitOfWork` |
| [application/repositories/crud_repository.py](../backend/competition_service/application/repositories/crud_repository.py) | `CrudRepository` |
| [application/repositories/external_identity_repository.py](../backend/competition_service/application/repositories/external_identity_repository.py) | `ExternalIdentityRepository` |
| [application/repositories/map_result_repository.py](../backend/competition_service/application/repositories/map_result_repository.py) | `MapResultRepository` |
| [application/repositories/match_lineup_repository.py](../backend/competition_service/application/repositories/match_lineup_repository.py) | `MatchLineupRepository` |
| [application/repositories/match_repository.py](../backend/competition_service/application/repositories/match_repository.py) | `MatchRepository` |
| [application/repositories/player_map_stats_repository.py](../backend/competition_service/application/repositories/player_map_stats_repository.py) | `PlayerMapStatsRepository` |
| [application/repositories/player_repository.py](../backend/competition_service/application/repositories/player_repository.py) | `PlayerRepository` |
| [application/repositories/team_membership_repository.py](../backend/competition_service/application/repositories/team_membership_repository.py) | `TeamMembershipRepository` |
| [application/repositories/team_repository.py](../backend/competition_service/application/repositories/team_repository.py) | `TeamRepository` |
| [application/repositories/tournament_repository.py](../backend/competition_service/application/repositories/tournament_repository.py) | `TournamentRepository` |
| [application/services/commands/import_match_service.py](../backend/competition_service/application/services/commands/import_match_service.py) | `ImportMatchService` |
| [application/services/commands/match_command_service.py](../backend/competition_service/application/services/commands/match_command_service.py) | `MatchCommandService` |
| [application/services/commands/player_command_service.py](../backend/competition_service/application/services/commands/player_command_service.py) | `PlayerCommandService` |
| [application/services/commands/team_command_service.py](../backend/competition_service/application/services/commands/team_command_service.py) | `TeamCommandService` |
| [application/services/commands/tournament_command_service.py](../backend/competition_service/application/services/commands/tournament_command_service.py) | `TournamentCommandService` |
| [application/services/queries/match_query_service.py](../backend/competition_service/application/services/queries/match_query_service.py) | `MatchQueryService` |
| [application/services/queries/player_query_service.py](../backend/competition_service/application/services/queries/player_query_service.py) | `PlayerQueryService` |
| [application/services/queries/team_query_service.py](../backend/competition_service/application/services/queries/team_query_service.py) | `TeamQueryService` |
| [application/services/queries/tournament_query_service.py](../backend/competition_service/application/services/queries/tournament_query_service.py) | `TournamentQueryService` |
| [bootstrap.py](../backend/competition_service/bootstrap.py) | `Container` |
| [domain/entities/external_identity.py](../backend/competition_service/domain/entities/external_identity.py) | `ExternalIdentity` |
| [domain/entities/map_result.py](../backend/competition_service/domain/entities/map_result.py) | `MapResult` |
| [domain/entities/match.py](../backend/competition_service/domain/entities/match.py) | `Match` |
| [domain/entities/match_lineup.py](../backend/competition_service/domain/entities/match_lineup.py) | `MatchLineup` |
| [domain/entities/player.py](../backend/competition_service/domain/entities/player.py) | `Player` |
| [domain/entities/player_map_stats.py](../backend/competition_service/domain/entities/player_map_stats.py) | `PlayerMapStats` |
| [domain/entities/team.py](../backend/competition_service/domain/entities/team.py) | `Team` |
| [domain/entities/team_membership.py](../backend/competition_service/domain/entities/team_membership.py) | `TeamMembership` |
| [domain/entities/tournament.py](../backend/competition_service/domain/entities/tournament.py) | `Tournament` |
| [domain/exceptions.py](../backend/competition_service/domain/exceptions.py) | `DomainError`, `VersionConflict` |
| [domain/services/match_result_validator.py](../backend/competition_service/domain/services/match_result_validator.py) | `MatchResultValidator` |
| [infrastructure/database/mappers/player_persistence_mapper.py](../backend/competition_service/infrastructure/database/mappers/player_persistence_mapper.py) | `PlayerPersistenceMapper` |
| [infrastructure/database/models/player_model.py](../backend/competition_service/infrastructure/database/models/player_model.py) | `PlayerModel` |
| [infrastructure/database/repositories/external_identity_repository_adapter.py](../backend/competition_service/infrastructure/database/repositories/external_identity_repository_adapter.py) | `ExternalIdentityRepositoryAdapter` |
| [infrastructure/database/repositories/map_result_repository_adapter.py](../backend/competition_service/infrastructure/database/repositories/map_result_repository_adapter.py) | `MapResultRepositoryAdapter` |
| [infrastructure/database/repositories/match_lineup_repository_adapter.py](../backend/competition_service/infrastructure/database/repositories/match_lineup_repository_adapter.py) | `MatchLineupRepositoryAdapter` |
| [infrastructure/database/repositories/match_repository_adapter.py](../backend/competition_service/infrastructure/database/repositories/match_repository_adapter.py) | `MatchRepositoryAdapter` |
| [infrastructure/database/repositories/player_map_stats_repository_adapter.py](../backend/competition_service/infrastructure/database/repositories/player_map_stats_repository_adapter.py) | `PlayerMapStatsRepositoryAdapter` |
| [infrastructure/database/repositories/player_repository_adapter.py](../backend/competition_service/infrastructure/database/repositories/player_repository_adapter.py) | `PlayerRepositoryAdapter` |
| [infrastructure/database/repositories/team_membership_repository_adapter.py](../backend/competition_service/infrastructure/database/repositories/team_membership_repository_adapter.py) | `TeamMembershipRepositoryAdapter` |
| [infrastructure/database/repositories/team_repository_adapter.py](../backend/competition_service/infrastructure/database/repositories/team_repository_adapter.py) | `TeamRepositoryAdapter` |
| [infrastructure/database/repositories/tournament_repository_adapter.py](../backend/competition_service/infrastructure/database/repositories/tournament_repository_adapter.py) | `TournamentRepositoryAdapter` |
| [infrastructure/database/unit_of_work_adapter.py](../backend/competition_service/infrastructure/database/unit_of_work_adapter.py) | `DatabaseUnitOfWork` |
| [presentation/api/controllers/match_controller.py](../backend/competition_service/presentation/api/controllers/match_controller.py) | `MatchController` |
| [presentation/api/controllers/player_controller.py](../backend/competition_service/presentation/api/controllers/player_controller.py) | `PlayerController` |
| [presentation/api/controllers/team_controller.py](../backend/competition_service/presentation/api/controllers/team_controller.py) | `TeamController` |
| [presentation/api/controllers/tournament_controller.py](../backend/competition_service/presentation/api/controllers/tournament_controller.py) | `TournamentController` |
| [presentation/api/mappers/player_api_mapper.py](../backend/competition_service/presentation/api/mappers/player_api_mapper.py) | `PlayerAPIMapper` |
| [presentation/api/schemas/player_request.py](../backend/competition_service/presentation/api/schemas/player_request.py) | `PlayerRequest` |
| [presentation/messaging/consumers/import_match_consumer.py](../backend/competition_service/presentation/messaging/consumers/import_match_consumer.py) | `ImportMatchConsumer` |
| [settings.py](../backend/competition_service/settings.py) | `Settings` |

## Content service

| Module | Declared classes |
| --- | --- |
| [application/dtos/article_commands.py](../backend/content_service/application/dtos/article_commands.py) | `CreateArticle`, `UpdateArticle` |
| [application/dtos/article_dto.py](../backend/content_service/application/dtos/article_dto.py) | `ArticleDTO` |
| [application/dtos/corpus_statistics_dto.py](../backend/content_service/application/dtos/corpus_statistics_dto.py) | `CorpusStatisticsDTO` |
| [application/dtos/distributed_query.py](../backend/content_service/application/dtos/distributed_query.py) | `DistributedAggregationQuery` |
| [application/dtos/document_query.py](../backend/content_service/application/dtos/document_query.py) | `DocumentQuery` |
| [application/dtos/extended_profile_commands.py](../backend/content_service/application/dtos/extended_profile_commands.py) | `CreateExtendedProfile`, `UpdateExtendedProfile` |
| [application/dtos/extended_profile_dto.py](../backend/content_service/application/dtos/extended_profile_dto.py) | `ExtendedProfileDTO` |
| [application/dtos/highlight_commands.py](../backend/content_service/application/dtos/highlight_commands.py) | `CreateHighlight`, `UpdateHighlight` |
| [application/dtos/highlight_dto.py](../backend/content_service/application/dtos/highlight_dto.py) | `HighlightDTO` |
| [application/dtos/interview_commands.py](../backend/content_service/application/dtos/interview_commands.py) | `CreateInterview`, `UpdateInterview` |
| [application/dtos/interview_dto.py](../backend/content_service/application/dtos/interview_dto.py) | `InterviewDTO` |
| [application/dtos/source_document_snapshot_dto.py](../backend/content_service/application/dtos/source_document_snapshot_dto.py) | `SourceDocumentSnapshotDTO` |
| [application/mappers/article_dto_mapper.py](../backend/content_service/application/mappers/article_dto_mapper.py) | `ArticleDTOMapper` |
| [application/mappers/extended_profile_dto_mapper.py](../backend/content_service/application/mappers/extended_profile_dto_mapper.py) | `ExtendedProfileDTOMapper` |
| [application/mappers/highlight_dto_mapper.py](../backend/content_service/application/mappers/highlight_dto_mapper.py) | `HighlightDTOMapper` |
| [application/mappers/interview_dto_mapper.py](../backend/content_service/application/mappers/interview_dto_mapper.py) | `InterviewDTOMapper` |
| [application/ports/cluster_status.py](../backend/content_service/application/ports/cluster_status.py) | `ClusterStatus` |
| [application/ports/corpus_statistics.py](../backend/content_service/application/ports/corpus_statistics.py) | `CorpusStatisticsReader` |
| [application/ports/corpus_store.py](../backend/content_service/application/ports/corpus_store.py) | `StoreUnavailable`, `EditConflict`, `DocumentNotEditable`, `CorpusStore` |
| [application/ports/distributed_aggregation.py](../backend/content_service/application/ports/distributed_aggregation.py) | `DistributedAggregationReader` |
| [application/ports/unit_of_work.py](../backend/content_service/application/ports/unit_of_work.py) | `UnitOfWork` |
| [application/repositories/article_repository.py](../backend/content_service/application/repositories/article_repository.py) | `ArticleRepository` |
| [application/repositories/crud_repository.py](../backend/content_service/application/repositories/crud_repository.py) | `CrudRepository` |
| [application/repositories/extended_profile_repository.py](../backend/content_service/application/repositories/extended_profile_repository.py) | `ExtendedProfileRepository` |
| [application/repositories/highlight_repository.py](../backend/content_service/application/repositories/highlight_repository.py) | `HighlightRepository` |
| [application/repositories/interview_repository.py](../backend/content_service/application/repositories/interview_repository.py) | `InterviewRepository` |
| [application/repositories/source_document_repository.py](../backend/content_service/application/repositories/source_document_repository.py) | `SourceDocumentRepository` |
| [application/services/commands/article_command_service.py](../backend/content_service/application/services/commands/article_command_service.py) | `ArticleCommandService` |
| [application/services/commands/corpus_command_service.py](../backend/content_service/application/services/commands/corpus_command_service.py) | `CorpusCommandService` |
| [application/services/commands/extended_profile_command_service.py](../backend/content_service/application/services/commands/extended_profile_command_service.py) | `ExtendedProfileCommandService` |
| [application/services/commands/highlight_command_service.py](../backend/content_service/application/services/commands/highlight_command_service.py) | `HighlightCommandService` |
| [application/services/commands/interview_command_service.py](../backend/content_service/application/services/commands/interview_command_service.py) | `InterviewCommandService` |
| [application/services/commands/source_document_command_service.py](../backend/content_service/application/services/commands/source_document_command_service.py) | `SourceDocumentCommandService` |
| [application/services/queries/article_query_service.py](../backend/content_service/application/services/queries/article_query_service.py) | `ArticleQueryService` |
| [application/services/queries/cluster_status_query_service.py](../backend/content_service/application/services/queries/cluster_status_query_service.py) | `ClusterStatusQueryService` |
| [application/services/queries/corpus_query_service.py](../backend/content_service/application/services/queries/corpus_query_service.py) | `CorpusQueryService` |
| [application/services/queries/corpus_statistics_query_service.py](../backend/content_service/application/services/queries/corpus_statistics_query_service.py) | `CorpusStatisticsQueryService` |
| [application/services/queries/distributed_aggregation_query_service.py](../backend/content_service/application/services/queries/distributed_aggregation_query_service.py) | `DistributedAggregationQueryService` |
| [application/services/queries/extended_profile_query_service.py](../backend/content_service/application/services/queries/extended_profile_query_service.py) | `ExtendedProfileQueryService` |
| [application/services/queries/highlight_query_service.py](../backend/content_service/application/services/queries/highlight_query_service.py) | `HighlightQueryService` |
| [application/services/queries/interview_query_service.py](../backend/content_service/application/services/queries/interview_query_service.py) | `InterviewQueryService` |
| [application/services/queries/player_profile_query_service.py](../backend/content_service/application/services/queries/player_profile_query_service.py) | `PlayerProfileReader`, `PlayerProfileQueryService` |
| [application/services/queries/source_document_query_service.py](../backend/content_service/application/services/queries/source_document_query_service.py) | `SourceDocumentQueryService` |
| [bootstrap.py](../backend/content_service/bootstrap.py) | `Container` |
| [domain/entities/article.py](../backend/content_service/domain/entities/article.py) | `Article` |
| [domain/entities/extended_profile.py](../backend/content_service/domain/entities/extended_profile.py) | `ExtendedProfile` |
| [domain/entities/highlight.py](../backend/content_service/domain/entities/highlight.py) | `Highlight` |
| [domain/entities/interview.py](../backend/content_service/domain/entities/interview.py) | `Interview` |
| [domain/entities/source_document.py](../backend/content_service/domain/entities/source_document.py) | `SourceDocument` |
| [domain/exceptions.py](../backend/content_service/domain/exceptions.py) | `DomainError`, `VersionConflict` |
| [domain/services/publication_policy.py](../backend/content_service/domain/services/publication_policy.py) | `PublicationPolicy` |
| [infrastructure/database/cluster_status.py](../backend/content_service/infrastructure/database/cluster_status.py) | `MongoClusterStatus` |
| [infrastructure/database/corpus_maintenance.py](../backend/content_service/infrastructure/database/corpus_maintenance.py) | `LoadJob`, `CorpusMaintenance` |
| [infrastructure/database/corpus_repository.py](../backend/content_service/infrastructure/database/corpus_repository.py) | `MongoCorpusRepository` |
| [infrastructure/database/corpus_statistics_adapter.py](../backend/content_service/infrastructure/database/corpus_statistics_adapter.py) | `MongoCorpusStatisticsReader` |
| [infrastructure/database/distributed_aggregation.py](../backend/content_service/infrastructure/database/distributed_aggregation.py) | `MongoDistributedAggregation` |
| [infrastructure/database/mappers/source_document_persistence_mapper.py](../backend/content_service/infrastructure/database/mappers/source_document_persistence_mapper.py) | `SourceDocumentPersistenceMapper` |
| [infrastructure/database/models/corpus_document.py](../backend/content_service/infrastructure/database/models/corpus_document.py) | `CorpusDocument` |
| [infrastructure/database/models/source_document_model.py](../backend/content_service/infrastructure/database/models/source_document_model.py) | `SourceDocumentModel` |
| [infrastructure/database/player_profiles.py](../backend/content_service/infrastructure/database/player_profiles.py) | `MongoPlayerProfiles` |
| [infrastructure/database/repositories/mongo_article_repository.py](../backend/content_service/infrastructure/database/repositories/mongo_article_repository.py) | `MongoArticleRepository` |
| [infrastructure/database/repositories/mongo_extended_profile_repository.py](../backend/content_service/infrastructure/database/repositories/mongo_extended_profile_repository.py) | `MongoExtendedProfileRepository` |
| [infrastructure/database/repositories/mongo_highlight_repository.py](../backend/content_service/infrastructure/database/repositories/mongo_highlight_repository.py) | `MongoHighlightRepository` |
| [infrastructure/database/repositories/mongo_interview_repository.py](../backend/content_service/infrastructure/database/repositories/mongo_interview_repository.py) | `MongoInterviewRepository` |
| [infrastructure/database/repositories/mongo_source_document_repository.py](../backend/content_service/infrastructure/database/repositories/mongo_source_document_repository.py) | `MongoSourceDocumentRepository` |
| [infrastructure/database/schema_migrations.py](../backend/content_service/infrastructure/database/schema_migrations.py) | `PreparedTarget`, `SchemaMigrator` |
| [infrastructure/database/unit_of_work_adapter.py](../backend/content_service/infrastructure/database/unit_of_work_adapter.py) | `MongoUnitOfWork` |
| [infrastructure/messaging/runtime_broker.py](../backend/content_service/infrastructure/messaging/runtime_broker.py) | `Broker` |
| [presentation/api/app.py](../backend/content_service/presentation/api/app.py) | `EditDocumentBody`, `LogLevelBody` |
| [presentation/api/controllers/article_controller.py](../backend/content_service/presentation/api/controllers/article_controller.py) | `ArticleController` |
| [presentation/api/controllers/cluster_status_controller.py](../backend/content_service/presentation/api/controllers/cluster_status_controller.py) | `ClusterStatusController` |
| [presentation/api/controllers/corpus_controller.py](../backend/content_service/presentation/api/controllers/corpus_controller.py) | `CorpusController` |
| [presentation/api/controllers/corpus_statistics_query_service_controller.py](../backend/content_service/presentation/api/controllers/corpus_statistics_query_service_controller.py) | `CorpusStatisticsQueryServiceController` |
| [presentation/api/controllers/distributed_aggregation_controller.py](../backend/content_service/presentation/api/controllers/distributed_aggregation_controller.py) | `DistributedAggregationController` |
| [presentation/api/controllers/extended_profile_controller.py](../backend/content_service/presentation/api/controllers/extended_profile_controller.py) | `ExtendedProfileController` |
| [presentation/api/controllers/highlight_controller.py](../backend/content_service/presentation/api/controllers/highlight_controller.py) | `HighlightController` |
| [presentation/api/controllers/interview_controller.py](../backend/content_service/presentation/api/controllers/interview_controller.py) | `InterviewController` |
| [presentation/api/controllers/source_document_controller.py](../backend/content_service/presentation/api/controllers/source_document_controller.py) | `SourceDocumentController` |
| [presentation/messaging/consumers/source_document_batch_consumer.py](../backend/content_service/presentation/messaging/consumers/source_document_batch_consumer.py) | `SourceDocumentBatchConsumer` |
| [settings.py](../backend/content_service/settings.py) | `Settings` |

## Analytics service

| Module | Declared classes |
| --- | --- |
| [application/dtos/comparison_query.py](../backend/analytics_service/application/dtos/comparison_query.py) | `ComparisonQuery` |
| [application/dtos/recommendation_dto.py](../backend/analytics_service/application/dtos/recommendation_dto.py) | `RecommendationDTO` |
| [application/dtos/relationship_dto.py](../backend/analytics_service/application/dtos/relationship_dto.py) | `RelationshipDTO` |
| [application/dtos/team_comparison_dto.py](../backend/analytics_service/application/dtos/team_comparison_dto.py) | `TeamComparisonDTO` |
| [application/ports/comparison_cache.py](../backend/analytics_service/application/ports/comparison_cache.py) | `ComparisonCache` |
| [application/ports/relationship_reader.py](../backend/analytics_service/application/ports/relationship_reader.py) | `RelationshipReader` |
| [application/ports/statistics_projection.py](../backend/analytics_service/application/ports/statistics_projection.py) | `StatisticsProjection` |
| [application/ports/statistics_reader.py](../backend/analytics_service/application/ports/statistics_reader.py) | `StatisticsReader` |
| [application/ports/unit_of_work.py](../backend/analytics_service/application/ports/unit_of_work.py) | `UnitOfWork` |
| [application/repositories/crud_repository.py](../backend/analytics_service/application/repositories/crud_repository.py) | `CrudRepository` |
| [application/services/commands/statistics_projection_service.py](../backend/analytics_service/application/services/commands/statistics_projection_service.py) | `StatisticsProjectionService` |
| [application/services/queries/comparison_service.py](../backend/analytics_service/application/services/queries/comparison_service.py) | `ComparisonService` |
| [application/services/queries/recommendation_service.py](../backend/analytics_service/application/services/queries/recommendation_service.py) | `RecommendationService` |
| [application/services/queries/relationship_service.py](../backend/analytics_service/application/services/queries/relationship_service.py) | `RelationshipService` |
| [bootstrap.py](../backend/analytics_service/bootstrap.py) | `Container` |
| [domain/entities/player_connection.py](../backend/analytics_service/domain/entities/player_connection.py) | `PlayerConnection` |
| [domain/entities/team_statistics.py](../backend/analytics_service/domain/entities/team_statistics.py) | `TeamStatistics` |
| [domain/exceptions.py](../backend/analytics_service/domain/exceptions.py) | `DomainError`, `VersionConflict` |
| [domain/services/statistics_calculator.py](../backend/analytics_service/domain/services/statistics_calculator.py) | `StatisticsCalculator` |
| [infrastructure/cache/comparison_cache_adapter.py](../backend/analytics_service/infrastructure/cache/comparison_cache_adapter.py) | `RedisComparisonCache` |
| [infrastructure/database/relationship_reader_adapter.py](../backend/analytics_service/infrastructure/database/relationship_reader_adapter.py) | `RelationshipReaderAdapter` |
| [infrastructure/database/statistics_projection_adapter.py](../backend/analytics_service/infrastructure/database/statistics_projection_adapter.py) | `StatisticsProjectionAdapter` |
| [infrastructure/database/statistics_reader_adapter.py](../backend/analytics_service/infrastructure/database/statistics_reader_adapter.py) | `StatisticsReaderAdapter` |
| [infrastructure/database/unit_of_work_adapter.py](../backend/analytics_service/infrastructure/database/unit_of_work_adapter.py) | `DatabaseUnitOfWork` |
| [presentation/api/controllers/comparison_service_controller.py](../backend/analytics_service/presentation/api/controllers/comparison_service_controller.py) | `ComparisonServiceController` |
| [presentation/api/controllers/recommendation_service_controller.py](../backend/analytics_service/presentation/api/controllers/recommendation_service_controller.py) | `RecommendationServiceController` |
| [presentation/api/controllers/relationship_service_controller.py](../backend/analytics_service/presentation/api/controllers/relationship_service_controller.py) | `RelationshipServiceController` |
| [presentation/messaging/consumers/statistics_event_consumer.py](../backend/analytics_service/presentation/messaging/consumers/statistics_event_consumer.py) | `StatisticsEventConsumer` |
| [settings.py](../backend/analytics_service/settings.py) | `Settings` |

## Search service

| Module | Declared classes |
| --- | --- |
| [application/dtos/full_text_query.py](../backend/search_service/application/dtos/full_text_query.py) | `FullTextQuery` |
| [application/dtos/search_history_dto.py](../backend/search_service/application/dtos/search_history_dto.py) | `SearchHistoryDTO` |
| [application/dtos/search_hit_dto.py](../backend/search_service/application/dtos/search_hit_dto.py) | `SearchHitDTO` |
| [application/dtos/search_query_dto.py](../backend/search_service/application/dtos/search_query_dto.py) | `SearchQueryDTO` |
| [application/dtos/search_result_dto.py](../backend/search_service/application/dtos/search_result_dto.py) | `SearchResultDTO` |
| [application/ports/document_index.py](../backend/search_service/application/ports/document_index.py) | `SearchBackendUnavailable`, `DocumentIndex` |
| [application/ports/search_cache.py](../backend/search_service/application/ports/search_cache.py) | `SearchCache` |
| [application/ports/search_history.py](../backend/search_service/application/ports/search_history.py) | `SearchHistory` |
| [application/ports/search_index.py](../backend/search_service/application/ports/search_index.py) | `SearchIndex` |
| [application/ports/search_reader.py](../backend/search_service/application/ports/search_reader.py) | `SearchReader` |
| [application/ports/search_state.py](../backend/search_service/application/ports/search_state.py) | `SearchState` |
| [application/ports/unit_of_work.py](../backend/search_service/application/ports/unit_of_work.py) | `UnitOfWork` |
| [application/repositories/crud_repository.py](../backend/search_service/application/repositories/crud_repository.py) | `CrudRepository` |
| [application/services/commands/document_indexing_service.py](../backend/search_service/application/services/commands/document_indexing_service.py) | `DocumentIndexingService` |
| [application/services/commands/indexing_service.py](../backend/search_service/application/services/commands/indexing_service.py) | `IndexingService` |
| [application/services/queries/full_text_search_service.py](../backend/search_service/application/services/queries/full_text_search_service.py) | `FullTextSearchService` |
| [application/services/queries/search_service.py](../backend/search_service/application/services/queries/search_service.py) | `SearchService` |
| [application/services/queries/search_statistics_query_service.py](../backend/search_service/application/services/queries/search_statistics_query_service.py) | `SearchStatisticsQueryService` |
| [bootstrap.py](../backend/search_service/bootstrap.py) | `Container` |
| [domain/entities/searchable_document.py](../backend/search_service/domain/entities/searchable_document.py) | `SearchableDocument` |
| [domain/exceptions.py](../backend/search_service/domain/exceptions.py) | `DomainError`, `VersionConflict` |
| [domain/services/light_stemmer.py](../backend/search_service/domain/services/light_stemmer.py) | `LightEnglishStemmer` |
| [domain/services/query_normalization_policy.py](../backend/search_service/domain/services/query_normalization_policy.py) | `QueryNormalizationPolicy` |
| [infrastructure/cache/redis_search_state.py](../backend/search_service/infrastructure/cache/redis_search_state.py) | `RedisSearchState` |
| [infrastructure/cache/search_cache_adapter.py](../backend/search_service/infrastructure/cache/search_cache_adapter.py) | `RedisSearchCache` |
| [infrastructure/database/unit_of_work_adapter.py](../backend/search_service/infrastructure/database/unit_of_work_adapter.py) | `DatabaseUnitOfWork` |
| [infrastructure/messaging/index_broker.py](../backend/search_service/infrastructure/messaging/index_broker.py) | `IndexBroker` |
| [infrastructure/search/elasticsearch_documents.py](../backend/search_service/infrastructure/search/elasticsearch_documents.py) | `ElasticsearchDocumentIndex` |
| [infrastructure/search/search_history_adapter.py](../backend/search_service/infrastructure/search/search_history_adapter.py) | `ElasticsearchHistory` |
| [infrastructure/search/search_index_adapter.py](../backend/search_service/infrastructure/search/search_index_adapter.py) | `ElasticsearchIndex` |
| [infrastructure/search/search_reader_adapter.py](../backend/search_service/infrastructure/search/search_reader_adapter.py) | `ElasticsearchReader` |
| [presentation/api/controllers/full_text_search_controller.py](../backend/search_service/presentation/api/controllers/full_text_search_controller.py) | `FullTextSearchController` |
| [presentation/api/controllers/search_service_controller.py](../backend/search_service/presentation/api/controllers/search_service_controller.py) | `SearchServiceController` |
| [presentation/api/controllers/search_statistics_query_service_controller.py](../backend/search_service/presentation/api/controllers/search_statistics_query_service_controller.py) | `SearchStatisticsQueryServiceController` |
| [presentation/messaging/consumers/document_index_consumer.py](../backend/search_service/presentation/messaging/consumers/document_index_consumer.py) | `DocumentIndexConsumer` |
| [presentation/messaging/consumers/indexing_event_consumer.py](../backend/search_service/presentation/messaging/consumers/indexing_event_consumer.py) | `IndexingEventConsumer` |
| [settings.py](../backend/search_service/settings.py) | `Settings` |

## Identity service

| Module | Declared classes |
| --- | --- |
| [application/dtos/account_dto.py](../backend/identity_service/application/dtos/account_dto.py) | `AccountDTO` |
| [application/dtos/bookmark_dto.py](../backend/identity_service/application/dtos/bookmark_dto.py) | `BookmarkDTO` |
| [application/dtos/credential_dto.py](../backend/identity_service/application/dtos/credential_dto.py) | `CredentialDTO` |
| [application/dtos/login_dto.py](../backend/identity_service/application/dtos/login_dto.py) | `LoginDTO` |
| [application/dtos/registration_dto.py](../backend/identity_service/application/dtos/registration_dto.py) | `RegistrationDTO` |
| [application/ports/credential_issuer.py](../backend/identity_service/application/ports/credential_issuer.py) | `CredentialIssuer` |
| [application/ports/password_hasher.py](../backend/identity_service/application/ports/password_hasher.py) | `PasswordHasher` |
| [application/ports/unit_of_work.py](../backend/identity_service/application/ports/unit_of_work.py) | `UnitOfWork` |
| [application/repositories/bookmark_repository.py](../backend/identity_service/application/repositories/bookmark_repository.py) | `BookmarkRepository` |
| [application/repositories/crud_repository.py](../backend/identity_service/application/repositories/crud_repository.py) | `CrudRepository` |
| [application/repositories/user_repository.py](../backend/identity_service/application/repositories/user_repository.py) | `UserRepository` |
| [application/services/commands/account_command_service.py](../backend/identity_service/application/services/commands/account_command_service.py) | `AccountCommandService` |
| [application/services/commands/bookmark_command_service.py](../backend/identity_service/application/services/commands/bookmark_command_service.py) | `BookmarkCommandService` |
| [application/services/queries/account_query_service.py](../backend/identity_service/application/services/queries/account_query_service.py) | `AccountQueryService` |
| [application/services/queries/bookmark_query_service.py](../backend/identity_service/application/services/queries/bookmark_query_service.py) | `BookmarkQueryService` |
| [bootstrap.py](../backend/identity_service/bootstrap.py) | `Container` |
| [domain/entities/bookmark.py](../backend/identity_service/domain/entities/bookmark.py) | `Bookmark` |
| [domain/entities/user.py](../backend/identity_service/domain/entities/user.py) | `User` |
| [domain/exceptions.py](../backend/identity_service/domain/exceptions.py) | `DomainError`, `VersionConflict` |
| [domain/services/bookmark_policy.py](../backend/identity_service/domain/services/bookmark_policy.py) | `BookmarkPolicy` |
| [infrastructure/database/mappers/user_persistence_mapper.py](../backend/identity_service/infrastructure/database/mappers/user_persistence_mapper.py) | `UserPersistenceMapper` |
| [infrastructure/database/models/user_model.py](../backend/identity_service/infrastructure/database/models/user_model.py) | `UserModel` |
| [infrastructure/database/repositories/bookmark_repository_adapter.py](../backend/identity_service/infrastructure/database/repositories/bookmark_repository_adapter.py) | `BookmarkRepositoryAdapter` |
| [infrastructure/database/repositories/user_repository_adapter.py](../backend/identity_service/infrastructure/database/repositories/user_repository_adapter.py) | `UserRepositoryAdapter` |
| [infrastructure/database/unit_of_work_adapter.py](../backend/identity_service/infrastructure/database/unit_of_work_adapter.py) | `DatabaseUnitOfWork` |
| [infrastructure/security/credential_issuer_adapter.py](../backend/identity_service/infrastructure/security/credential_issuer_adapter.py) | `CredentialIssuerAdapter` |
| [infrastructure/security/password_hasher_adapter.py](../backend/identity_service/infrastructure/security/password_hasher_adapter.py) | `PasswordHashingAdapter` |
| [presentation/api/controllers/account_command_service_controller.py](../backend/identity_service/presentation/api/controllers/account_command_service_controller.py) | `AccountCommandServiceController` |
| [presentation/api/controllers/account_query_service_controller.py](../backend/identity_service/presentation/api/controllers/account_query_service_controller.py) | `AccountQueryServiceController` |
| [presentation/api/controllers/bookmark_command_service_controller.py](../backend/identity_service/presentation/api/controllers/bookmark_command_service_controller.py) | `BookmarkCommandServiceController` |
| [presentation/api/controllers/bookmark_query_service_controller.py](../backend/identity_service/presentation/api/controllers/bookmark_query_service_controller.py) | `BookmarkQueryServiceController` |
| [settings.py](../backend/identity_service/settings.py) | `Settings` |

## Ingestion service

| Module | Declared classes |
| --- | --- |
| [application/dtos/job_progress_dto.py](../backend/ingestion_service/application/dtos/job_progress_dto.py) | `JobProgressDTO` |
| [application/dtos/provider_metadata_dto.py](../backend/ingestion_service/application/dtos/provider_metadata_dto.py) | `ProviderMetadataDTO` |
| [application/dtos/start_import_dto.py](../backend/ingestion_service/application/dtos/start_import_dto.py) | `StartImportDTO` |
| [application/dtos/start_replay_dto.py](../backend/ingestion_service/application/dtos/start_replay_dto.py) | `StartReplayDTO` |
| [application/ports/command_publisher.py](../backend/ingestion_service/application/ports/command_publisher.py) | `CommandPublisher` |
| [application/ports/dataset_reader.py](../backend/ingestion_service/application/ports/dataset_reader.py) | `DatasetReader` |
| [application/ports/metadata_provider.py](../backend/ingestion_service/application/ports/metadata_provider.py) | `MetadataProvider` |
| [application/ports/rate_controller.py](../backend/ingestion_service/application/ports/rate_controller.py) | `RateController` |
| [application/ports/replay_store.py](../backend/ingestion_service/application/ports/replay_store.py) | `ReplayStoreUnavailable`, `ReplayStore` |
| [application/ports/unit_of_work.py](../backend/ingestion_service/application/ports/unit_of_work.py) | `UnitOfWork` |
| [application/repositories/crud_repository.py](../backend/ingestion_service/application/repositories/crud_repository.py) | `CrudRepository` |
| [application/repositories/enrichment_job_repository.py](../backend/ingestion_service/application/repositories/enrichment_job_repository.py) | `EnrichmentJobRepository` |
| [application/repositories/identity_candidate_repository.py](../backend/ingestion_service/application/repositories/identity_candidate_repository.py) | `IdentityCandidateRepository` |
| [application/repositories/import_job_repository.py](../backend/ingestion_service/application/repositories/import_job_repository.py) | `ImportJobRepository` |
| [application/repositories/replay_job_repository.py](../backend/ingestion_service/application/repositories/replay_job_repository.py) | `ReplayJobRepository` |
| [application/repositories/validation_issue_repository.py](../backend/ingestion_service/application/repositories/validation_issue_repository.py) | `ValidationIssueRepository` |
| [application/services/commands/batch_completion_service.py](../backend/ingestion_service/application/services/commands/batch_completion_service.py) | `BatchCompletionService` |
| [application/services/commands/enrichment_service.py](../backend/ingestion_service/application/services/commands/enrichment_service.py) | `EnrichmentService` |
| [application/services/commands/import_review_service.py](../backend/ingestion_service/application/services/commands/import_review_service.py) | `ImportReviewService` |
| [application/services/commands/import_service.py](../backend/ingestion_service/application/services/commands/import_service.py) | `ImportService` |
| [application/services/commands/replay_command_service.py](../backend/ingestion_service/application/services/commands/replay_command_service.py) | `ReplayCommandService` |
| [application/services/commands/replay_operations.py](../backend/ingestion_service/application/services/commands/replay_operations.py) | `ReplayOperations` |
| [application/services/queries/import_query_service.py](../backend/ingestion_service/application/services/queries/import_query_service.py) | `ImportQueryService` |
| [application/services/queries/replay_monitor.py](../backend/ingestion_service/application/services/queries/replay_monitor.py) | `ReplayMonitor` |
| [application/services/queries/replay_query_service.py](../backend/ingestion_service/application/services/queries/replay_query_service.py) | `ReplayQueryService` |
| [bootstrap.py](../backend/ingestion_service/bootstrap.py) | `Container` |
| [domain/entities/enrichment_job.py](../backend/ingestion_service/domain/entities/enrichment_job.py) | `EnrichmentJob` |
| [domain/entities/identity_candidate.py](../backend/ingestion_service/domain/entities/identity_candidate.py) | `IdentityCandidate` |
| [domain/entities/import_job.py](../backend/ingestion_service/domain/entities/import_job.py) | `ImportJob` |
| [domain/entities/replay_job.py](../backend/ingestion_service/domain/entities/replay_job.py) | `ReplayJob` |
| [domain/entities/validation_issue.py](../backend/ingestion_service/domain/entities/validation_issue.py) | `ValidationIssue` |
| [domain/exceptions.py](../backend/ingestion_service/domain/exceptions.py) | `DomainError`, `VersionConflict` |
| [domain/services/entity_resolver.py](../backend/ingestion_service/domain/services/entity_resolver.py) | `EntityResolver` |
| [infrastructure/database/mappers/import_job_persistence_mapper.py](../backend/ingestion_service/infrastructure/database/mappers/import_job_persistence_mapper.py) | `ImportJobPersistenceMapper` |
| [infrastructure/database/models/import_job_model.py](../backend/ingestion_service/infrastructure/database/models/import_job_model.py) | `ImportJobModel` |
| [infrastructure/database/models/replay_job_document.py](../backend/ingestion_service/infrastructure/database/models/replay_job_document.py) | `ReplayJobDocument` |
| [infrastructure/database/replay_store.py](../backend/ingestion_service/infrastructure/database/replay_store.py) | `Conflict`, `SnapshotChanged`, `ProductionLimits`, `PreparedSnapshot`, `MongoReplayStore` |
| [infrastructure/database/repositories/enrichment_job_repository_adapter.py](../backend/ingestion_service/infrastructure/database/repositories/enrichment_job_repository_adapter.py) | `EnrichmentJobRepositoryAdapter` |
| [infrastructure/database/repositories/identity_candidate_repository_adapter.py](../backend/ingestion_service/infrastructure/database/repositories/identity_candidate_repository_adapter.py) | `IdentityCandidateRepositoryAdapter` |
| [infrastructure/database/repositories/import_job_repository_adapter.py](../backend/ingestion_service/infrastructure/database/repositories/import_job_repository_adapter.py) | `ImportJobRepositoryAdapter` |
| [infrastructure/database/repositories/replay_job_repository_adapter.py](../backend/ingestion_service/infrastructure/database/repositories/replay_job_repository_adapter.py) | `ReplayJobRepositoryAdapter` |
| [infrastructure/database/repositories/validation_issue_repository_adapter.py](../backend/ingestion_service/infrastructure/database/repositories/validation_issue_repository_adapter.py) | `ValidationIssueRepositoryAdapter` |
| [infrastructure/database/unit_of_work_adapter.py](../backend/ingestion_service/infrastructure/database/unit_of_work_adapter.py) | `DatabaseUnitOfWork` |
| [infrastructure/datasets/dataset_reader_adapter.py](../backend/ingestion_service/infrastructure/datasets/dataset_reader_adapter.py) | `KaggleAndTextFileReader` |
| [infrastructure/datasets/load_generator.py](../backend/ingestion_service/infrastructure/datasets/load_generator.py) | `LoadSnapshot` |
| [infrastructure/datasets/prepare_corpus.py](../backend/ingestion_service/infrastructure/datasets/prepare_corpus.py) | `CorpusSource` |
| [infrastructure/datasets/synthetic_rules.py](../backend/ingestion_service/infrastructure/datasets/synthetic_rules.py) | `Pseudonyms` |
| [infrastructure/messaging/command_publisher_adapter.py](../backend/ingestion_service/infrastructure/messaging/command_publisher_adapter.py) | `RabbitMQCommandPublisher` |
| [infrastructure/messaging/runtime_broker.py](../backend/ingestion_service/infrastructure/messaging/runtime_broker.py) | `Broker` |
| [infrastructure/pacing/rate_controller_adapter.py](../backend/ingestion_service/infrastructure/pacing/rate_controller_adapter.py) | `AsyncioRateController` |
| [infrastructure/providers/liquipedia_adapter.py](../backend/ingestion_service/infrastructure/providers/liquipedia_adapter.py) | `LiquipediaAdapter` |
| [infrastructure/providers/pandascore_adapter.py](../backend/ingestion_service/infrastructure/providers/pandascore_adapter.py) | `PandaScoreAdapter` |
| [presentation/api/app.py](../backend/ingestion_service/presentation/api/app.py) | `RateBody`, `StartBody` |
| [presentation/api/controllers/enrichment_service_controller.py](../backend/ingestion_service/presentation/api/controllers/enrichment_service_controller.py) | `EnrichmentServiceController` |
| [presentation/api/controllers/import_query_service_controller.py](../backend/ingestion_service/presentation/api/controllers/import_query_service_controller.py) | `ImportQueryServiceController` |
| [presentation/api/controllers/import_review_service_controller.py](../backend/ingestion_service/presentation/api/controllers/import_review_service_controller.py) | `ImportReviewServiceController` |
| [presentation/api/controllers/import_service_controller.py](../backend/ingestion_service/presentation/api/controllers/import_service_controller.py) | `ImportServiceController` |
| [presentation/api/controllers/replay_command_service_controller.py](../backend/ingestion_service/presentation/api/controllers/replay_command_service_controller.py) | `ReplayCommandServiceController` |
| [presentation/api/controllers/replay_controller.py](../backend/ingestion_service/presentation/api/controllers/replay_controller.py) | `ReplayController` |
| [presentation/api/controllers/replay_query_service_controller.py](../backend/ingestion_service/presentation/api/controllers/replay_query_service_controller.py) | `ReplayQueryServiceController` |
| [presentation/messaging/consumers/batch_completed_consumer.py](../backend/ingestion_service/presentation/messaging/consumers/batch_completed_consumer.py) | `BatchCompletedConsumer` |
| [settings.py](../backend/ingestion_service/settings.py) | `Settings` |

## Contracts

| Module | Declared classes |
| --- | --- |
| [live_logs.py](../backend/contracts/live_logs.py) | `LiveLogFormatter` |
| [messages.py](../backend/contracts/messages.py) | `MessageHeaders`, `ChangeNotification`, `BatchCompleted`, `SourceDocumentRecord`, `StoreSourceDocumentBatch`, `PlayerStatRecord`, `MatchRecord`, `ImportMatchBatch`, `ScheduleJob`, `IndexableSourceDocument`, `IndexSourceDocuments` |
