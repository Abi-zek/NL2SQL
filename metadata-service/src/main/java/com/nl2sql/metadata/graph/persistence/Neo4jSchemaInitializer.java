package com.nl2sql.metadata.graph.persistence;

import org.neo4j.driver.Driver;
import org.neo4j.driver.Session;
import org.springframework.stereotype.Component;

import java.util.List;

@Component
public class Neo4jSchemaInitializer {

    private final Driver driver;

    public Neo4jSchemaInitializer(Driver driver) {
        this.driver = driver;
    }

    public void ensureConstraints() {
        List<String> constraints = List.of(
                "CREATE CONSTRAINT db_catalog_id IF NOT EXISTS FOR (n:Database) REQUIRE n.catalogDatabaseId IS UNIQUE",
                "CREATE CONSTRAINT schema_catalog_id IF NOT EXISTS FOR (n:Schema) REQUIRE n.catalogSchemaId IS UNIQUE",
                "CREATE CONSTRAINT table_catalog_id IF NOT EXISTS FOR (n:Table) REQUIRE n.catalogTableId IS UNIQUE",
                "CREATE CONSTRAINT column_catalog_id IF NOT EXISTS FOR (n:Column) REQUIRE n.catalogColumnId IS UNIQUE",
                "CREATE CONSTRAINT term_semantic_id IF NOT EXISTS FOR (n:BusinessTerm) REQUIRE n.semanticTermId IS UNIQUE",
                "CREATE CONSTRAINT metric_semantic_id IF NOT EXISTS FOR (n:Metric) REQUIRE n.semanticMetricId IS UNIQUE",
                "CREATE CONSTRAINT dimension_semantic_id IF NOT EXISTS FOR (n:Dimension) REQUIRE n.semanticColumnId IS UNIQUE"
        );
        try (Session session = driver.session()) {
            for (String cypher : constraints) {
                session.run(cypher).consume();
            }
        }
    }
}
