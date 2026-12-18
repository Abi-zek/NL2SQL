package com.nl2sql.metadata.graph.service;

import com.nl2sql.metadata.graph.model.GraphJoinPath;
import com.nl2sql.metadata.graph.model.GraphMetricDetail;
import com.nl2sql.metadata.graph.model.GraphRelationshipEdge;
import com.nl2sql.metadata.graph.model.GraphStatusResponse;
import com.nl2sql.metadata.graph.model.GraphTableNode;
import org.neo4j.driver.Driver;
import org.neo4j.driver.Session;
import org.neo4j.driver.types.Path;
import org.neo4j.driver.types.Relationship;
import org.springframework.stereotype.Service;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.NoSuchElementException;

@Service
public class GraphQueryService {

    private static final int MAX_ALLOWED_DEPTH = 5;
    private final Driver driver;

    public GraphQueryService(Driver driver) {
        this.driver = driver;
    }

    public GraphStatusResponse getStatus() {
        try (Session session = driver.session()) {
            Map<String, Long> nodeCounts = new LinkedHashMap<>();
            var nRes = session.run("MATCH (n) UNWIND labels(n) AS lbl RETURN lbl, count(*) AS cnt");
            while (nRes.hasNext()) {
                var rec = nRes.next();
                nodeCounts.put(rec.get("lbl").asString(), rec.get("cnt").asLong());
            }

            Map<String, Long> relCounts = new LinkedHashMap<>();
            var rRes = session.run("MATCH ()-[r]->() RETURN type(r) AS relType, count(*) AS cnt");
            while (rRes.hasNext()) {
                var rec = rRes.next();
                relCounts.put(rec.get("relType").asString(), rec.get("cnt").asLong());
            }

            var tsRes = session.run("MATCH (d:Database) RETURN d.lastSynchronizedAt AS ts LIMIT 1");
            String lastSync = tsRes.hasNext() ? tsRes.next().get("ts").asString("") : "";

            return new GraphStatusResponse("CONNECTED", lastSync, nodeCounts, relCounts);
        }
    }

    public List<GraphTableNode> listTables() {
        try (Session session = driver.session()) {
            var res = session.run("""
                    MATCH (t:Table)
                    RETURN t.catalogTableId AS id, t.schemaName AS schema, t.tableName AS name,
                           t.tableType AS type, t.businessName AS bname, t.domain AS domain
                    ORDER BY t.schemaName, t.tableName
                    """);
            List<GraphTableNode> list = new ArrayList<>();
            while (res.hasNext()) {
                var r = res.next();
                list.add(new GraphTableNode(
                        r.get("id").asLong(),
                        r.get("schema").asString(""),
                        r.get("name").asString(""),
                        r.get("type").asString(""),
                        r.get("bname").asString(""),
                        r.get("domain").asString("")
                ));
            }
            return list;
        }
    }

    public List<GraphRelationshipEdge> getTableRelationships(Long tableId) {
        try (Session session = driver.session()) {
            var res = session.run("""
                    MATCH (st:Table)-[r:REFERENCES|APPROVED_JOIN]->(tt:Table)
                    WHERE st.catalogTableId = $tableId OR tt.catalogTableId = $tableId
                    RETURN type(r) AS rType,
                           st.catalogTableId AS sId, st.tableName AS sName,
                           tt.catalogTableId AS tId, tt.tableName AS tName,
                           coalesce(r.constraintName, r.joinName, '') AS name,
                           coalesce(r.joinType, 'INNER') AS joinType,
                           coalesce(r.origin, '') AS origin,
                           coalesce(r.approvalStatus, '') AS approvalStatus,
                           coalesce(r.sourceColumnIds, []) AS sColIds,
                           coalesce(r.sourceColumnNames, []) AS sColNames,
                           coalesce(r.targetColumnIds, []) AS tColIds,
                           coalesce(r.targetColumnNames, []) AS tColNames
                    """, Map.of("tableId", tableId));

            List<GraphRelationshipEdge> edges = new ArrayList<>();
            while (res.hasNext()) {
                var r = res.next();
                edges.add(new GraphRelationshipEdge(
                        r.get("rType").asString(),
                        r.get("sId").asLong(),
                        r.get("sName").asString(),
                        r.get("tId").asLong(),
                        r.get("tName").asString(),
                        r.get("name").asString(),
                        r.get("joinType").asString(),
                        r.get("origin").asString(),
                        r.get("approvalStatus").asString(),
                        r.get("sColIds").asList(v -> v.asLong()),
                        r.get("sColNames").asList(v -> v.asString()),
                        r.get("tColIds").asList(v -> v.asLong()),
                        r.get("tColNames").asList(v -> v.asString())
                ));
            }
            return edges;
        }
    }

    public List<GraphJoinPath> traverseFromTables(List<Long> startTableIds, int maxDepth) {
        if (startTableIds == null || startTableIds.isEmpty()) {
            throw new IllegalArgumentException("startTableIds must not be empty");
        }
        int depth = Math.min(Math.max(maxDepth, 1), MAX_ALLOWED_DEPTH);

        try (Session session = driver.session()) {
            String cypher = String.format("""
                    MATCH p = (start:Table)-[:REFERENCES|APPROVED_JOIN*1..%d]-(other:Table)
                    WHERE start.catalogTableId IN $startIds AND start <> other
                    RETURN p
                    LIMIT 50
                    """, depth);
            var res = session.run(cypher, Map.of("startIds", startTableIds));
            List<GraphJoinPath> paths = new ArrayList<>();
            while (res.hasNext()) {
                paths.add(toJoinPath(res.next().get("p").asPath()));
            }
            return paths;
        }
    }

    public List<GraphJoinPath> findJoinPaths(List<Long> tableIds, int maxDepth) {
        if (tableIds == null || tableIds.size() < 2) {
            throw new IllegalArgumentException("At least 2 tableIds are required to find join paths");
        }
        int depth = Math.min(Math.max(maxDepth, 1), MAX_ALLOWED_DEPTH);
        List<GraphJoinPath> allPaths = new ArrayList<>();

        try (Session session = driver.session()) {
            for (int i = 0; i < tableIds.size() - 1; i++) {
                Long srcId = tableIds.get(i);
                Long tgtId = tableIds.get(i + 1);
                String cypher = String.format("""
                        MATCH p = allShortestPaths((a:Table {catalogTableId: $srcId})-[:REFERENCES|APPROVED_JOIN*1..%d]-(b:Table {catalogTableId: $tgtId}))
                        RETURN p
                        LIMIT 10
                        """, depth);
                var res = session.run(cypher, Map.of("srcId", srcId, "tgtId", tgtId));
                while (res.hasNext()) {
                    allPaths.add(toJoinPath(res.next().get("p").asPath()));
                }
            }
        }
        return allPaths;
    }

    public GraphMetricDetail getMetricDetail(Long metricId) {
        try (Session session = driver.session()) {
            var res = session.run("""
                    MATCH (m:Metric {semanticMetricId: $metricId})-[:USES_TABLE]->(t:Table)
                    OPTIONAL MATCH (m)-[:USES_COLUMN]->(c:Column)
                    RETURN m.semanticMetricId AS id, m.metricName AS name, m.description AS desc,
                           m.calculationFormula AS formula, m.unit AS unit,
                           t.catalogTableId AS tableId, t.tableName AS tableName,
                           collect(c.columnName) AS cols
                    """, Map.of("metricId", metricId));
            if (!res.hasNext()) {
                throw new NoSuchElementException("Metric not found in graph with id: " + metricId);
            }
            var r = res.next();
            return new GraphMetricDetail(
                    r.get("id").asLong(),
                    r.get("name").asString(),
                    r.get("desc").asString(""),
                    r.get("formula").asString(""),
                    r.get("unit").asString(""),
                    r.get("tableId").asLong(),
                    r.get("tableName").asString(),
                    r.get("cols").asList(v -> v.asString())
            );
        }
    }

    /**
     * Integration hook for semantic retrieval: given catalogue table IDs from /api/semantic/search,
     * returns connected graph paths (up to 2 hops) for SQL context construction.
     */
    public List<GraphJoinPath> getContextForTables(List<Long> catalogTableIds) {
        return traverseFromTables(catalogTableIds, 2);
    }

    private GraphJoinPath toJoinPath(Path path) {
        List<Long> tableIds = new ArrayList<>();
        List<String> tableNames = new ArrayList<>();
        path.nodes().forEach(n -> {
            tableIds.add(n.get("catalogTableId").asLong());
            tableNames.add(n.get("tableName").asString(""));
        });

        List<GraphRelationshipEdge> edges = new ArrayList<>();
        for (Relationship rel : path.relationships()) {
            edges.add(new GraphRelationshipEdge(
                    rel.type(),
                    null, null, null, null,
                    rel.get("constraintName").asString(rel.get("joinName").asString("")),
                    rel.get("joinType").asString("INNER"),
                    rel.get("origin").asString(""),
                    rel.get("approvalStatus").asString(""),
                    rel.get("sourceColumnIds").isNull() ? List.of() : rel.get("sourceColumnIds").asList(v -> v.asLong()),
                    rel.get("sourceColumnNames").isNull() ? List.of() : rel.get("sourceColumnNames").asList(v -> v.asString()),
                    rel.get("targetColumnIds").isNull() ? List.of() : rel.get("targetColumnIds").asList(v -> v.asLong()),
                    rel.get("targetColumnNames").isNull() ? List.of() : rel.get("targetColumnNames").asList(v -> v.asString())
            ));
        }
        return new GraphJoinPath(path.length(), tableIds, tableNames, edges);
    }
}
