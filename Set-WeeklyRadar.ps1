param(
    [Parameter(Mandatory = $true)]
    [ValidateNotNullOrEmpty()]
    [string[]]$Area,
    [Parameter(Mandatory = $true)]
    [DayOfWeek]$Day,
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^(?:[01]\d|2[0-3]):[0-5]\d$')]
    [string]$Time,
    [switch]$Preview,
    [switch]$Replace
)

$ErrorActionPreference = 'Stop'
[string[]]$areas = foreach ($item in $Area) {
    $name = ([string]$item).Trim()
    if ($name -notmatch '\A[\w \-]{2,100}\z') {
        throw 'Each research area must contain 2 to 100 letters, digits, underscores, spaces or hyphens.'
    }
    $name
}
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$application = Join-Path $PSScriptRoot 'radar_app.py'
if (!(Test-Path -LiteralPath $python -PathType Leaf)) {
    throw 'Run this script from the installed radar folder after installation.'
}
$taskName = 'Biosborka Radar Weekly'
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$areaArguments = foreach ($name in $areas) { '--weekly-area "{0}"' -f $name }
$arguments = '-X utf8 "{0}" {1} --with-publications' -f $application, ($areaArguments -join ' ')
$at = [DateTime]::Today.Add([TimeSpan]::ParseExact($Time, 'hh\:mm', [Globalization.CultureInfo]::InvariantCulture))
$action = New-ScheduledTaskAction -Execute $python -Argument $arguments -WorkingDirectory $PSScriptRoot
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $Day.ToString() -At $at
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 2)
if ($Preview) {
    [pscustomobject]@{
        Name = $taskName
        User = $user
        Area = if ($areas.Count -eq 1) { $areas[0] } else { $null }
        Areas = $areas
        Day = $Day.ToString()
        LocalTime = $Time
        Executable = $action.Execute
        Arguments = $action.Arguments
        WeeksInterval = $trigger.WeeksInterval
        RunWhenUserIsLoggedOn = $true
    } | ConvertTo-Json
    return
}

$existing = Get-ScheduledTask -TaskName $taskName -TaskPath '\' -ErrorAction SilentlyContinue
if ($existing -and !$Replace) {
    throw 'The weekly task already exists. Review it and use -Replace to update it.'
}
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force:$Replace
