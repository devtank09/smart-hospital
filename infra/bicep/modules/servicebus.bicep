// Service Bus Standard namespace; topics + subscriptions with SQL filters exactly per docs/04-events-spec.md §4.
param location string
param tags object
param name string

var topics = [
  {
    name: 'patient-events'
    subs: [
      { name: 'billing', types: [ 'PatientRegistered' ] }
      { name: 'emr', types: [ 'PatientRegistered' ] }
      { name: 'notification', types: [ 'PatientRegistered' ] }
    ]
  }
  {
    name: 'appointment-events'
    subs: [
      { name: 'notification', types: [ 'AppointmentBooked', 'AppointmentRescheduled', 'AppointmentCancelled', 'WaitlistSlotOffered' ] }
      { name: 'doctor-staff', types: [ 'AppointmentBooked', 'AppointmentRescheduled', 'AppointmentCancelled' ] }
      { name: 'emr', types: [ 'PatientCheckedIn' ] }
      { name: 'agent-layer', types: [ 'AppointmentBooked', 'AppointmentRescheduled', 'AppointmentCancelled', 'PatientCheckedIn', 'AppointmentNoShow' ] }
    ]
  }
  {
    name: 'emr-events'
    subs: [
      { name: 'lab', types: [ 'LabOrdered' ] }
      { name: 'pharmacy', types: [ 'PrescriptionIssued' ] }
      { name: 'billing', types: [ 'EncounterClosed' ] }
      { name: 'agent-layer', types: [ 'PrescriptionIssued', 'EncounterClosed' ] }
    ]
  }
  {
    name: 'lab-events'
    subs: [
      { name: 'emr', types: [ 'LabResultReady' ] }
      { name: 'billing', types: [ 'LabResultReady' ] }
      { name: 'notification', types: [ 'LabResultReady', 'CriticalLabValueDetected' ] }
      { name: 'agent-layer', types: [ 'LabResultReady', 'CriticalLabValueDetected' ] }
    ]
  }
  {
    name: 'pharmacy-events'
    subs: [
      { name: 'billing', types: [ 'MedicationDispensed' ] }
      { name: 'emr', types: [ 'MedicationDispensed' ] }
      { name: 'notification', types: [ 'StockBelowReorderLevel' ] }
      { name: 'agent-layer', types: [ 'StockBelowReorderLevel' ] }
    ]
  }
  {
    name: 'bed-events'
    subs: [
      { name: 'billing', types: [ 'PatientAdmitted', 'PatientTransferred', 'PatientDischarged', 'AdmissionCancelled' ] }
      { name: 'emr', types: [ 'PatientAdmitted', 'PatientDischarged', 'AdmissionCancelled' ] }
      { name: 'notification', types: [ 'PatientAdmitted', 'PatientDischarged' ] }
      { name: 'agent-layer', types: [ 'PatientAdmitted', 'PatientTransferred', 'PatientDischarged' ] }
    ]
  }
  {
    name: 'billing-events'
    subs: [
      { name: 'notification', types: [ 'InvoiceGenerated', 'PaymentReceived' ] }
    ]
  }
]

resource sb 'Microsoft.ServiceBus/namespaces@2022-10-01-preview' = {
  name: name
  location: location
  tags: tags
  sku: { name: 'Standard', tier: 'Standard' }
  properties: {
    disableLocalAuth: false // emulator parity; cloud apps use managed identity (SERVICEBUS_NAMESPACE)
    minimumTlsVersion: '1.2'
  }
}

module topicMods 'servicebus-topic.bicep' = [for t in topics: {
  name: 'sbtopic-${t.name}'
  params: {
    namespaceName: sb.name
    topicName: t.name
    subscriptions: t.subs
  }
}]

output id string = sb.id
output name string = sb.name
output topicNames array = [for t in topics: t.name]
