# Multi-arch (linux/arm64 + linux/amd64) build for Standalone FDI
# Apache KIE DMN 1.5 (kie-dmn-core 10.0.0 + kie-dmn-validation 10.0.0) REST service.

FROM maven:3.9-eclipse-temurin-21-alpine AS builder
WORKDIR /build

COPY pom.xml .
RUN mvn -B -q dependency:go-offline

COPY src ./src
RUN mvn -B -q package -DskipTests

FROM eclipse-temurin:21-jre-alpine AS runtime

RUN apk add --no-cache wget && addgroup -S fdi && adduser -S fdi -G fdi
WORKDIR /app

COPY --from=builder /build/target/fdi-dmn-service.jar /app/fdi-dmn-service.jar
COPY --from=builder /build/target/libs /app/libs

ENV DMN_PORT=8090
ENV JAVA_OPTS="-Xms64m -Xmx256m -XX:MaxMetaspaceSize=128m -Xss512k"

USER fdi
EXPOSE 8090

HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=5 \
  CMD wget -qO- http://127.0.0.1:8090/q/health/ready || exit 1

ENTRYPOINT ["sh", "-c", "exec java $JAVA_OPTS -cp '/app/fdi-dmn-service.jar:/app/libs/*' com.fdi.dmn.DmnServiceApplication"]
