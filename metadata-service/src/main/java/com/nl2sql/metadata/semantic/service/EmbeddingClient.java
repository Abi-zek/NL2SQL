package com.nl2sql.metadata.semantic.service;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.client.SimpleClientHttpRequestFactory;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;

import java.util.Map;

@Component
public class EmbeddingClient {

    private final RestClient restClient;

    public EmbeddingClient(@Value("${nl2sql.embedding.url:http://localhost:8001}") String baseUrl) {
        this.restClient = RestClient.builder()
                .requestFactory(new SimpleClientHttpRequestFactory())
                .baseUrl(baseUrl)
                .build();
    }

    public EmbedResult embedPassage(String text) {
        return callEmbed("/embed/passage", text);
    }

    public EmbedResult embedQuery(String text) {
        return callEmbed("/embed/query", text);
    }

    private EmbedResult callEmbed(String path, String text) {
        EmbedResponse response = restClient.post()
                .uri(path)
                .body(Map.of("text", text))
                .retrieve()
                .body(EmbedResponse.class);
        if (response == null || response.embedding() == null) {
            throw new IllegalStateException("Empty response from embedding service at " + path);
        }
        return new EmbedResult(response.model(), response.embedding());
    }

    public record EmbedResult(String modelName, float[] embedding) {
    }

    private record EmbedResponse(String model, int dimension, float[] embedding) {
    }
}
