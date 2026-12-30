@description('Name of the website resource.')
param siteName string = 'mosaic'

@description('Region for the resource. Pages are served globally either way.')
@allowed(['eastasia', 'centralus', 'eastus2', 'westus2', 'westeurope'])
param location string = 'eastasia'

@description('Where cost alerts are sent.')
param alertEmail string

@description('First day of the month the budget was created. Keep it the same on later deployments.')
param budgetStartDate string

resource site 'Microsoft.Web/staticSites@2023-12-01' = {
  name: siteName
  location: location
  sku: {
    name: 'Free'
    tier: 'Free'
  }
  properties: {}
}

// Alerts only: Azure budgets do not stop spending.
resource budget 'Microsoft.Consumption/budgets@2023-11-01' = {
  name: '${siteName}-budget'
  properties: {
    category: 'Cost'
    amount: 1
    timeGrain: 'Monthly'
    timePeriod: {
      startDate: budgetStartDate
    }
    notifications: {
      anySpend: {
        enabled: true
        operator: 'GreaterThan'
        threshold: 1
        contactEmails: [alertEmail]
      }
    }
  }
}

output siteUrl string = 'https://${site.properties.defaultHostname}'
