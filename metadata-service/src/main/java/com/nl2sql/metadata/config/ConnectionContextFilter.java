package com.nl2sql.metadata.config;

import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import org.springframework.core.Ordered;
import org.springframework.core.annotation.Order;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;

import java.io.IOException;

@Component
@Order(Ordered.HIGHEST_PRECEDENCE)
public class ConnectionContextFilter extends OncePerRequestFilter {

    public static final String HEADER_NAME = "X-Connection-Id";
    public static final String PARAM_NAME = "connectionId";

    @Override
    protected void doFilterInternal(
            HttpServletRequest request,
            HttpServletResponse response,
            FilterChain filterChain
    ) throws ServletException, IOException {
        String connectionId = request.getHeader(HEADER_NAME);
        if (connectionId == null || connectionId.isBlank()) {
            connectionId = request.getParameter(PARAM_NAME);
        }
        try {
            ConnectionContextHolder.setConnectionId(connectionId);
            filterChain.doFilter(request, response);
        } finally {
            ConnectionContextHolder.clear();
        }
    }
}
