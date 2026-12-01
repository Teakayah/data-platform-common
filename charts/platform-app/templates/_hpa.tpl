{{- define "platform-app.hpa" -}}
{{- if .Values.hpa.enabled -}}
{{- $component := default "app" .component -}}
apiVersion: autoscaling/v2
kind: HorizontalPodAutoscaler
metadata:
  name: {{ include "platform-app.fullname" . }}-{{ $component }}
  namespace: {{ .Release.Namespace }}
  labels:
    {{- include "platform-app.labels" . | nindent 4 }}
    app.kubernetes.io/component: {{ $component }}
spec:
  scaleTargetRef:
    apiVersion: apps/v1
    kind: Deployment
    name: {{ include "platform-app.fullname" . }}-{{ $component }}
  minReplicas: {{ default 2 .Values.hpa.minReplicas }}
  maxReplicas: {{ default 6 .Values.hpa.maxReplicas }}
  metrics:
    - type: Resource
      resource:
        name: cpu
        target:
          type: Utilization
          averageUtilization: {{ default 75 .Values.hpa.targetCPUUtilizationPercentage }}
{{- end -}}
{{- end -}}
