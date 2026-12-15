{{- define "platform-app.deployment" -}}
{{- $component := default "app" .component -}}
{{- $secure := ne .Values.environment "development" -}}
{{- if and $secure (not (and .Values.redis.tls.enabled .Values.redis.auth.enabled)) }}
  {{- fail "Redis TLS and authentication are required outside development" }}
{{- end -}}
{{- $listener := and $secure (has $component (list "app" "api" "ui")) -}}
{{- $command := .command -}}
{{- if and $listener $command -}}
  {{- if eq $component "api" -}}
    {{- $command = concat $command (list "--ssl-certfile" "/etc/platform/tls/tls.crt" "--ssl-keyfile" "/etc/platform/tls/tls.key") -}}
  {{- else -}}
    {{- $command = concat $command (list "--server.sslCertFile=/etc/platform/tls/tls.crt" "--server.sslKeyFile=/etc/platform/tls/tls.key") -}}
  {{- end -}}
{{- end -}}
{{- $isSyncWorker := eq $component "sync-worker" -}}
{{- if or (not $isSyncWorker) .Values.syncWorker.enabled -}}
{{- $replicas := ternary 1 (default 1 .Values.replicas) $isSyncWorker -}}
{{- $defaultImage := ternary .Values.syncWorker.image .Values.image $isSyncWorker -}}
apiVersion: apps/v1
kind: Deployment
metadata:
  name: {{ include "platform-app.fullname" . }}-{{ $component }}
  namespace: {{ .Release.Namespace }}
  labels:
    {{- include "platform-app.labels" . | nindent 4 }}
    app.kubernetes.io/component: {{ $component }}
spec:
  replicas: {{ $replicas }}
  {{- if $isSyncWorker }}
  strategy:
    type: Recreate
  {{- end }}
  selector:
    matchLabels:
      {{- include "platform-app.selectorLabels" . | nindent 6 }}
      app.kubernetes.io/component: {{ $component }}
  template:
    metadata:
      labels:
        {{- include "platform-app.selectorLabels" . | nindent 8 }}
        app.kubernetes.io/component: {{ $component }}
    spec:
      serviceAccountName: {{ include "platform-app.serviceAccountName" . }}
      automountServiceAccountToken: false
      securityContext:
        runAsNonRoot: {{ .Values.securityContext.runAsNonRoot | default true }}
        runAsUser: {{ .Values.securityContext.runAsUser | default 1000 }}
        runAsGroup: {{ .Values.securityContext.runAsGroup | default 1000 }}
        fsGroup: {{ .Values.securityContext.fsGroup | default 1000 }}
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: {{ $component }}
          image: {{ include "platform-app.image" (default $defaultImage .image) }}
          imagePullPolicy: {{ default "IfNotPresent" .Values.image.pullPolicy }}
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: {{ .Values.securityContext.readOnlyRootFilesystem | default true }}
            capabilities:
              drop:
                - ALL
          {{- if $command }}
          command:
            {{- toYaml $command | nindent 12 }}
          {{- end }}
          {{- if has $component (list "app" "api" "ui") }}
          ports:
            - name: {{ ternary "https" "http" $listener }}
              containerPort: {{ default .Values.service.targetPort .port }}
              protocol: TCP
          {{- end }}
          {{- $redisCA := .Values.redis.tls.caSecret | default dict }}
          # Explicit env / secretKeyRef only (no envFrom)
          env:
            {{- if $secure }}
            - name: SSL_CERT_FILE
              value: /etc/platform/trust/ca.crt
            {{- end }}
            - name: ENVIRONMENT
              value: {{ .Values.environment | quote }}
            - name: ENABLE_MOCK_AUTH
              value: {{ ternary "true" "false" (and (eq .Values.environment "development") .Values.auth.enableMockAuth) | quote }}
            {{- if .Values.auth.tenantId }}
            - name: TENANT_ID
              value: {{ .Values.auth.tenantId | quote }}
            {{- end }}
            {{- if .Values.auth.clientId }}
            - name: CLIENT_ID
              value: {{ .Values.auth.clientId | quote }}
            {{- end }}
            {{- if .Values.auth.apiAudience }}
            - name: API_AUDIENCE
              value: {{ .Values.auth.apiAudience | quote }}
            {{- end }}
            {{- if .Values.redis.auth.existingSecret }}
            - name: REDIS_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: {{ .Values.redis.auth.existingSecret }}
                  key: {{ default "password" .Values.redis.auth.existingSecretKey }}
            {{- end }}
            - name: REDIS_URL
              valueFrom:
                secretKeyRef:
                  name: {{ .Values.redis.urlSecret.name | quote }}
                  key: {{ .Values.redis.urlSecret.key | quote }}
            {{- if $redisCA.name }}
            - name: REDIS_TLS_CA_FILE
              value: /etc/platform/redis/ca.crt
            {{- end }}
            {{- range $k, $v := .Values.config }}
            {{- if and $secure (eq $k "SSL_CERT_FILE") }}
            {{- fail "SSL_CERT_FILE is managed by the platform chart" }}
            {{- end }}
            {{- if and $secure (has $k (list "TABLE_DATA_API_URL" "DD_API_URL" "ADMIN_CONSOLE_API_URL" "PORTAL_API_URL" "PORTAL_BASE_URL" "DATA_DICTIONARY_URL" "DD_APP_URL" "DD_DEMO_HANDOFF_PORTAL_URL" "REDIRECT_URI" "ADMIN_CONSOLE_REDIRECT_URI")) $v (not (hasPrefix "https://" $v)) }}
            {{- fail (printf "config.%s requires HTTPS outside development" $k) }}
            {{- end }}
            {{- if has $k (list "ENVIRONMENT" "ENABLE_MOCK_AUTH" "TENANT_ID" "CLIENT_ID" "API_AUDIENCE" "REDIS_PASSWORD" "REDIS_URL" "REDIS_TLS_CA_FILE") }}
            {{- fail (printf "config.%s is managed by the platform chart" $k) }}
            {{- end }}
            - name: {{ $k }}
              value: {{ $v | quote }}
            {{- end }}
            {{- range $k, $ref := .Values.secrets }}
            {{- if $ref }}
            {{- if or (and $secure (eq $k "SSL_CERT_FILE")) (has $k (list "ENVIRONMENT" "ENABLE_MOCK_AUTH" "TENANT_ID" "CLIENT_ID" "API_AUDIENCE" "REDIS_PASSWORD" "REDIS_URL" "REDIS_TLS_CA_FILE")) (hasKey $.Values.config $k) }}
            {{- fail (printf "secrets.%s duplicates an environment variable" $k) }}
            {{- end }}
            - name: {{ $k }}
              valueFrom:
                secretKeyRef:
                  name: {{ $ref.name }}
                  key: {{ $ref.key }}
            {{- end }}
            {{- end }}
          {{- if and (not $isSyncWorker) .livenessPath }}
          livenessProbe:
            httpGet:
              path: {{ .livenessPath }}
              port: {{ ternary "https" "http" $listener }}
              scheme: {{ ternary "HTTPS" "HTTP" $listener }}
            initialDelaySeconds: 15
            periodSeconds: 20
          {{- end }}
          {{- if and (not $isSyncWorker) .readinessPath }}
          readinessProbe:
            httpGet:
              path: {{ .readinessPath }}
              port: {{ ternary "https" "http" $listener }}
              scheme: {{ ternary "HTTPS" "HTTP" $listener }}
            initialDelaySeconds: 10
            periodSeconds: 10
          {{- end }}
          resources:
            {{- toYaml .Values.resources | nindent 12 }}
          volumeMounts:
            {{- if $secure }}
            - name: service-trust
              mountPath: /etc/platform/trust
              readOnly: true
            {{- end }}
            {{- if $listener }}
            - name: service-tls
              mountPath: /etc/platform/tls
              readOnly: true
            {{- end }}
            - name: tmp-dir
              mountPath: /tmp
            {{- if .Values.persistence.enabled }}
            - name: data-volume
              mountPath: {{ default "/var/data/snapshots" .Values.persistence.mountPath }}
              readOnly: {{ not $isSyncWorker }}
            {{- end }}
            {{- if $redisCA.name }}
            - name: redis-ca
              mountPath: /etc/platform/redis
              readOnly: true
            {{- end }}
            {{- with .extraVolumeMounts }}
            {{- toYaml . | nindent 12 }}
            {{- end }}
      volumes:
        {{- if $secure }}
        - name: service-trust
          configMap:
            name: {{ default "platform-service-ca" .Values.serviceCAConfigMap | quote }}
            items:
              - key: ca.crt
                path: ca.crt
        {{- end }}
        {{- if $listener }}
        - name: service-tls
          secret:
            secretName: {{ include "platform-app.fullname" . }}-{{ $component }}-tls
            defaultMode: 0440
        {{- end }}
        - name: tmp-dir
          emptyDir:
            sizeLimit: 256Mi
        {{- if .Values.persistence.enabled }}
        - name: data-volume
          persistentVolumeClaim:
            claimName: {{ include "platform-app.fullname" . }}
        {{- end }}
        {{- if $redisCA.name }}
        - name: redis-ca
          secret:
            secretName: {{ $redisCA.name }}
            items:
              - key: {{ default "ca.crt" $redisCA.key }}
                path: ca.crt
        {{- end }}
        {{- with .extraVolumes }}
        {{- toYaml . | nindent 8 }}
        {{- end }}
{{- end -}}
{{- end -}}
