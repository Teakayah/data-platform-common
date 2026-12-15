{{- define "platform-app.service" -}}
{{- if .Values.service.enabled -}}
{{- $component := default "app" .component -}}
apiVersion: v1
kind: Service
metadata:
  name: {{ include "platform-app.fullname" . }}-{{ $component }}
  namespace: {{ .Release.Namespace }}
  labels:
    {{- include "platform-app.labels" . | nindent 4 }}
    app.kubernetes.io/component: {{ $component }}
spec:
  type: {{ default "ClusterIP" .Values.service.type }}
  selector:
    {{- include "platform-app.selectorLabels" . | nindent 4 }}
    app.kubernetes.io/component: {{ $component }}
  ports:
    - name: {{ ternary "http" "https" (eq .Values.environment "development") }}
      port: {{ default 8000 .Values.service.port }}
      targetPort: {{ default 8000 .Values.service.targetPort }}
      protocol: TCP
{{- end -}}
{{- end -}}
