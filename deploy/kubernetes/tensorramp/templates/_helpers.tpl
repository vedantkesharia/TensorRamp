{{- define "tr.image" -}}
{{ .name }}{{ with .digest }}@{{ . }}{{ end }}
{{- end }}

{{- define "tr.labels" -}}
app.kubernetes.io/part-of: tensorramp
app.kubernetes.io/component: {{ .component }}
app.kubernetes.io/managed-by: {{ .root.Release.Service }}
helm.sh/chart: {{ .root.Chart.Name }}-{{ .root.Chart.Version }}
{{- end }}

{{- /* Pod settings that every service shares. No service here talks to the Kubernetes API. */ -}}
{{- define "tr.pod" -}}
automountServiceAccountToken: false
enableServiceLinks: false
serviceAccountName: {{ .component }}
securityContext:
  runAsNonRoot: true
  runAsUser: {{ .uid }}
  runAsGroup: {{ .uid }}
  fsGroup: {{ .uid }}
  fsGroupChangePolicy: OnRootMismatch
  seccompProfile: {type: RuntimeDefault}
{{- with .root.Values.nodeSelector }}
nodeSelector: {{ toJson . }}
{{- end }}
{{- end }}

{{- define "tr.container" -}}
imagePullPolicy: {{ .Values.imagePullPolicy }}
securityContext:
  allowPrivilegeEscalation: false
  readOnlyRootFilesystem: true
  capabilities: {drop: [ALL]}
{{- end }}

{{- /* The owner of the tables: only for init containers that change the schema, the roles or the registered store. */ -}}
{{- define "tr.databaseOwner" -}}
- name: TENSORRAMP_DATABASE_URL
  valueFrom: {secretKeyRef: {name: {{ .Values.secrets.database }}, key: url}}
{{- end }}

{{- /* A restricted role, see backend/tensorramp/database_roles.py. */ -}}
{{- define "tr.databaseRole" -}}
- name: TENSORRAMP_DATABASE_URL
  valueFrom: {secretKeyRef: {name: {{ .root.Values.secrets.databaseRoles }}, key: {{ .role }}-url}}
{{- end }}

{{- define "tr.claim" -}}
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: {{ .name }}
  namespace: {{ .namespace }}
  annotations: {helm.sh/resource-policy: keep}  # uninstalling the chart never deletes data
  labels: {app.kubernetes.io/part-of: tensorramp}
spec:
  accessModes: [ReadWriteOnce]
  {{- with .root.Values.storageClassName }}
  storageClassName: {{ . }}
  {{- end }}
  resources: {requests: {storage: {{ .size }}}}
{{- end }}
