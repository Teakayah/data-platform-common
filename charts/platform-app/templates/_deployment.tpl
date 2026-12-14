{{- define "platform-app.deployment" -}}
{{- $component := default "app" .component -}}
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
          {{- if .command }}
          command:
            {{- toYaml .command | nindent 12 }}
          {{- end }}
          {{- if not $isSyncWorker }}
          ports:
            - name: http
              containerPort: {{ default .Values.service.targetPort .port }}
              protocol: TCP
          {{- end }}
          {{- $redisCA := .Values.redis.tls.caSecret | default dict }}
          # Explicit env / secretKeyRef only (no envFrom)
          env:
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
            {{- if has $k (list "ENVIRONMENT" "ENABLE_MOCK_AUTH" "TENANT_ID" "CLIENT_ID" "API_AUDIENCE" "REDIS_PASSWORD" "REDIS_URL" "REDIS_TLS_CA_FILE") }}
            {{- fail (printf "config.%s is managed by the platform chart" $k) }}
            {{- end }}
            - name: {{ $k }}
              value: {{ $v | quote }}
            {{- end }}
            {{- range $k, $ref := .Values.secrets }}
            {{- if $ref }}
            {{- if or (has $k (list "ENVIRONMENT" "ENABLE_MOCK_AUTH" "TENANT_ID" "CLIENT_ID" "API_AUDIENCE" "REDIS_PASSWORD" "REDIS_URL" "REDIS_TLS_CA_FILE")) (hasKey $.Values.config $k) }}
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
              port: http
            initialDelaySeconds: 15
            periodSeconds: 20
          {{- end }}
          {{- if and (not $isSyncWorker) .readinessPath }}
          readinessProbe:
            httpGet:
              path: {{ .readinessPath }}
              port: http
            initialDelaySeconds: 10
            periodSeconds: 10
          {{- end }}
          resources:
            {{- toYaml .Values.resources | nindent 12 }}
          volumeMounts:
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
