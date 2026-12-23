# Multi-arch (linux/arm64 + linux/amd64) runtime image for the custom
# Apache KIE DMN 1.5 (Kogito / Quarkus) calculation & policy decision service.
# Application JAR will be wired in Sprint 2 (Golden Vector parity gate).

FROM eclipse-temurin:21-jre-alpine AS runtime

RUN addgroup -S fdi && adduser -S fdi -G fdi
WORKDIR /app

ENV JAVA_OPTS="-Xms64m -Xmx256m -XX:MaxMetaspaceSize=128m -XX:+UseSerialGC -Xss512k"

USER fdi
EXPOSE 8090

# Sprint 2 replaces placeholder with Quarkus fast-jar build stage
CMD ["sh", "-c", "echo 'Kogito/Quarkus Apache KIE DMN 1.5 service placeholder — implemented in Sprint 2' && sleep infinity"]
