{{- define "platform-app.deployment" -}}
{{- $component := default "app" .component -}}
{{- $isSyncWorker := eq $component "sync-worker" -}}
{{- $replicas := ternary 1 (default 1 .Values.replicas) $isSyncWorker -}}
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
          image: {{ include "platform-app.image" (default .Values.image .image) }}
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
              containerPort: {{ default 8000 .port }}
              protocol: TCP
          {{- end }}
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
            {{- range $k, $v := .Values.config }}
            - name: {{ $k }}
              value: {{ $v | quote }}
            {{- end }}
            {{- range $k, $ref := .Values.secrets }}
            - name: {{ $k }}
              valueFrom:
                secretKeyRef:
                  name: {{ $ref.name }}
                  key: {{ $ref.key }}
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
          volumeMounts:
            - name: tmp-dir
              mountPath: /tmp
            {{- if .Values.persistence.enabled }}
            - name: data-volume
              mountPath: {{ default "/var/data/snapshots" .Values.persistence.mountPath }}
            {{- end }}
      volumes:
        - name: tmp-dir
          emptyDir: {}
        {{- if .Values.persistence.enabled }}
        - name: data-volume
          persistentVolumeClaim:
            claimName: {{ include "platform-app.fullname" . }}
        {{- end }}
{{- end -}}
